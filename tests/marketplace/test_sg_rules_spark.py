"""Run the Singapore (SG) Marketplace rules on a local Spark session with good and bad values.

Each SG rule in the pack YAML files runs through DQX ``apply_checks_by_metadata``,
with ANSI mode on and off. The checksum rules (NRIC/FIN, UEN, vehicle plate) are
also compared with independent Python references on thousands of random values.
The quoted ``is_in_list`` rules of the other regions run here too.

Needs Java, pyspark 3.5, python-stdnum and the DQX source (dqx/src on PYTHONPATH).
``bash scripts/check.sh`` runs it in step 1c. The test skips when pyspark is not installed.
"""

import datetime as dt
import os
import random
import re
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

pyspark = pytest.importorskip("pyspark")
stdnum_uen = pytest.importorskip("stdnum.sg.uen")

from databricks.labs.dqx.engine import DQEngine, DQEngineCore  # noqa: E402
from databricks.sdk import WorkspaceClient  # noqa: E402
from pyspark.sql import SparkSession  # noqa: E402
from pyspark.sql import types as T  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
PACKS = ROOT / "dqx/app/src/databricks_labs_dqx_app/backend/marketplace/packs"
SLOT_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
D = dt.date
N = Decimal


def _load_rules() -> dict[str, dict]:
    rules = {}
    for path in sorted(PACKS.glob("*.yaml")):
        for rule in yaml.safe_load(path.read_text(encoding="utf-8"))["rules"]:
            assert rule["name"] not in rules, f"duplicate rule name {rule['name']}"
            rules[rule["name"]] = rule
    return rules


RULES = _load_rules()
SG_RULES = sorted(n for n, r in RULES.items() if "singapore" in r.get("regions", []))
LIST_RULES = sorted(
    n for n, r in RULES.items() if r["check"]["function"] == "is_in_list" and "singapore" not in r.get("regions", [])
)


# ---------------------------------------------------------------------------
# Independent Python references
# ---------------------------------------------------------------------------


def nric_ok(value: str, prefixes: str = "STFGM") -> bool:
    """NRIC/FIN checksum, written from the nric npm package (index rotation for M)."""
    v = value.strip().upper()
    if not re.fullmatch(f"[{prefixes}][0-9]{{7}}[A-Z]", v):
        return False
    total = sum(int(d) * w for d, w in zip(v[1:8], (2, 7, 6, 5, 4, 3, 2), strict=True))
    index = ({"T": 4, "G": 4, "M": 3}.get(v[0], 0) + total) % 11
    if v[0] in "ST":
        return v[8] == "JZIHGFEDCBA"[index]
    if v[0] in "FG":
        return v[8] == "XWUTRQPNMLK"[index]
    return v[8] == "KLJNPQRTUWX"[10 - index]


def plate_ok(value: str) -> bool:
    """Vehicle plate checksum, written from the Wikipedia description."""
    m = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,3})([A-Z])", value.replace(" ", "").upper())
    if not m:
        return False
    prefix, number, check = m.groups()
    letters = prefix[-2:]
    values = [0, ord(letters) - 64] if len(letters) == 1 else [ord(c) - 64 for c in letters]
    values += [int(c) for c in number.zfill(4)]
    total = sum(a * b for a, b in zip(values, (9, 4, 5, 4, 3, 2), strict=True))
    return check == "AZYXUTSRPMLKJHGEDCB"[total % 19]


def uen_ok(value: str) -> bool:
    return stdnum_uen.is_valid(value)


def _rand_nric(rng: random.Random) -> str:
    prefix = rng.choice("STFGMSTFGMAX")
    digits = "".join(rng.choice("0123456789") for _ in range(7))
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    if rng.random() < 0.5:
        for c in letters:
            if nric_ok(prefix + digits + c):
                value = prefix + digits + c
                break
        else:
            value = prefix + digits + rng.choice(letters)
    else:
        value = prefix + digits + rng.choice(letters)
    if rng.random() < 0.1:
        value = value.lower()
    if rng.random() < 0.05:
        value = f" {value} "
    if rng.random() < 0.05:
        value = value[:-2]
    return value


def _rand_uen(rng: random.Random) -> str:
    kind = rng.choice(["rob", "roc", "other", "junk"])
    if kind == "rob":
        body = "".join(rng.choice("0123456789") for _ in range(8))
        good = stdnum_uen.calc_business_check_digit(body)
    elif kind == "roc":
        body = str(rng.randint(1950, 2030)) + "".join(rng.choice("0123456789") for _ in range(5))
        good = stdnum_uen.calc_local_company_check_digit(body)
    elif kind == "other":
        etype = rng.choice([*stdnum_uen.OTHER_UEN_ENTITY_TYPES, "XX", "AB"])
        body = rng.choice("RSTQ") + f"{rng.randint(0, 99):02d}" + etype + f"{rng.randint(0, 9999):04d}"
        good = stdnum_uen.calc_other_check_digit(body) if body[0] in "RST" else "A"
    else:
        return "".join(rng.choice("0123456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(rng.choice([8, 9, 10])))
    check = good if rng.random() < 0.6 else rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
    value = body + check
    return value.lower() if rng.random() < 0.1 else value


def _rand_plate(rng: random.Random) -> str:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    prefix = "".join(rng.choice(letters) for _ in range(rng.randint(1, 3)))
    number = str(rng.randint(1, 9999)) if rng.random() < 0.95 else "0" + str(rng.randint(1, 999))
    candidates = [c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if plate_ok(prefix + number + c)]
    check = candidates[0] if candidates and rng.random() < 0.5 else rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    sep = " " if rng.random() < 0.3 else ""
    return f"{prefix}{sep}{number}{sep}{check}"


# ---------------------------------------------------------------------------
# Spark helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module", params=[False, True], ids=["ansi_off", "ansi_on"])
def engine(request):
    # The Python workers must use this interpreter (Decimal rows go through them).
    os.environ["PYSPARK_PYTHON"] = sys.executable
    os.environ["PYSPARK_DRIVER_PYTHON"] = sys.executable
    # Local only: bind to the loopback address (some sandboxes cannot resolve their own host name).
    os.environ.setdefault("SPARK_LOCAL_IP", "127.0.0.1")
    os.environ.setdefault("SPARK_LOCAL_HOSTNAME", "localhost")
    spark = (
        SparkSession.builder.master("local[1]")
        .appName("kilnworks-sg-rules")
        .config("spark.ui.enabled", "false")
        .config("spark.driver.host", "localhost")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.session.timeZone", "Asia/Singapore")
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel("ERROR")
    spark.conf.set("spark.sql.ansi.enabled", str(request.param).lower())
    return spark, DQEngineCore(workspace_client=MagicMock(spec=WorkspaceClient), spark=spark)


def _bind(check: dict) -> dict:
    """Replace each {{slot}} with the column of the same name."""

    def bind(value):
        if isinstance(value, str):
            if value.strip().startswith("{{") and SLOT_RE.fullmatch(value.strip()):
                return SLOT_RE.fullmatch(value.strip()).group(1)
            return SLOT_RE.sub(lambda m: f"`{m.group(1)}`", value)
        if isinstance(value, list):
            return [bind(v) for v in value]
        return value

    return {"function": check["function"], "arguments": {k: bind(v) for k, v in check["arguments"].items()}}


def _spark_type(value) -> T.DataType:
    if isinstance(value, Decimal):
        return T.DecimalType(18, 5)
    if isinstance(value, dt.date):
        return T.DateType()
    return T.StringType()


def run_rule(engine, name: str, columns: list[str], rows: list[tuple]) -> list[bool]:
    """Return pass (True) or fail (False) for each row."""
    spark, eng = engine
    rule = RULES[name]
    types = []
    for i, col in enumerate(columns):
        sample = next((r[i] for r in rows if r[i] is not None), "")
        types.append(T.StructField(col, _spark_type(sample), True))
    schema = T.StructType([T.StructField("_row", T.IntegerType(), False), *types])
    df = spark.createDataFrame([(i, *r) for i, r in enumerate(rows)], schema)
    check = {"criticality": rule.get("criticality", "error"), "check": _bind(rule["check"]), "name": "r"}
    assert not DQEngine.validate_checks([check]).has_errors, DQEngine.validate_checks([check]).to_string()
    out = eng.apply_checks_by_metadata(df, [check])
    flag = "_warnings" if check["criticality"] == "warn" else "_errors"
    result = {r["_row"]: r[flag] is None for r in out.select("_row", flag).collect()}
    return [result[i] for i in range(len(rows))]


# ---------------------------------------------------------------------------
# Good and bad values for every SG rule: (columns, [(row, expected_pass), ...])
# ---------------------------------------------------------------------------

CASES: dict[str, tuple[list[str], list[tuple[tuple, bool]]]] = {
    "Valid Singapore NRIC/FIN format": (
        ["nric"],
        [
            (("S1234567D",), True),
            (("t1234567a",), True),
            (("M1134985K",), True),
            ((None,), True),
            (("S123456D",), False),
            (("A1234567D",), False),
            (("S1234567",), False),
            (("S1234567D ",), False),
        ],
    ),
    "Valid Singapore NRIC/FIN check letter": (
        ["nric"],
        [
            (("S1234567D",), True),
            (("s1234567d",), True),
            ((" S1234567D ",), True),
            ((None,), True),
            (("S1234567A",), False),
            (("X1234567D",), False),
            (("S12345678",), False),
        ],
    ),
    "Valid Singapore citizen or PR NRIC": (
        ["nric"],
        [
            (("S1234567D",), True),
            (("S0000001I",), True),
            ((None,), True),
            (("S1234567A",), False),
            (("F1234567N",), False),
        ],
    ),
    "Valid Singapore FIN for foreigners": (
        ["fin"],
        [
            (("F1234567N",), True),
            (("G1234567X",), True),
            (("M1234567K",), True),
            ((None,), True),
            (("S1234567D",), False),
            (("F1234567A",), False),
        ],
    ),
    "Singapore NRIC prefix must match residency status": (
        ["nric", "residency_status"],
        [
            (("S1234567D", "Singapore Citizen"), True),
            (("T0123456A", "PR"), True),
            (("G1234567X", "Foreigner"), True),
            (("S1234567D", "unknown"), True),
            ((None, "PR"), True),
            (("S1234567D", "Foreigner"), False),
            (("F1234567N", "permanent resident"), False),
            (("M1234567K", "SC"), False),
        ],
    ),
    "Singapore NRIC prefix must match birth year": (
        ["nric", "birth_date"],
        [
            (("S1234567D", D(1985, 1, 1)), True),
            (("T0312345A", D(2003, 5, 5)), True),
            (("F1234567N", D(2005, 1, 1)), True),
            (("S1234567D", None), True),
            (("T0123456A", D(1999, 12, 31)), False),
            (("S0123456A", D(2000, 1, 1)), False),
        ],
    ),
    "Singapore NRIC must be masked": (
        ["nric"],
        [
            (("SXXXX567D",), True),
            (("*****567D",), True),
            ((None,), True),
            (("S1234567D",), False),
            (("s1234567d",), False),
        ],
    ),
    "Free text must not contain a Singapore NRIC": (
        ["text"],
        [
            (("Call 91234567 about the case",), True),
            (("ref XS1234567DX",), True),
            ((None,), True),
            (("NRIC S1234567D given",), False),
            (("S1234567D",), False),
            (("id:t0123456z.",), False),
        ],
    ),
    "Valid Singapore residency status": (
        ["residency_status"],
        [
            (("Singapore Citizen",), True),
            (("permanent resident",), True),
            (("SPR",), True),
            ((None,), True),
            (("Tourist",), False),
            (("Citizen of Singapore",), False),
        ],
    ),
    "Valid Singapore MOM pass type": (
        ["pass_type"],
        [
            (("Employment Pass",), True),
            (("Dependant's Pass",), True),
            (("S PASS",), True),
            (("Overseas Networks & Expertise Pass",), True),
            ((None,), True),
            (("Student Pass",), False),
            (("EP",), False),
            (("Dependants Pass",), False),
        ],
    ),
    "Valid Singapore CMIO race": (
        ["race"],
        [
            (("Chinese",), True),
            (("MALAY",), True),
            (("others",), True),
            ((None,), True),
            (("Other Race",), False),
        ],
    ),
    "Valid Singapore mobile number (E.164)": (
        ["phone"],
        [
            (("+6591234567",), True),
            (("+6581234567",), True),
            (("+6598765432",), True),
            ((None,), True),
            (("+6599123456",), False),
            (("+6561234567",), False),
            (("91234567",), False),
            (("+659123456",), False),
        ],
    ),
    "Valid Singapore mobile number (local)": (
        ["phone"],
        [
            (("91234567",), True),
            (("9123 4567",), True),
            (("81234567",), True),
            (("61234567",), False),
            (("99123456",), False),
            (("+6591234567",), False),
            (("9123-4567",), False),
        ],
    ),
    "Valid Singapore landline number (E.164)": (
        ["phone"],
        [
            (("+6561234567",), True),
            (("+6591234567",), False),
            (("61234567",), False),
        ],
    ),
    "Valid Singapore phone number (E.164)": (
        ["phone"],
        [
            (("+6531234567",), True),
            (("+6561234567",), True),
            (("+6581234567",), True),
            (("+6591234567",), True),
            (("+6571234567",), False),
            (("+65 91234567",), False),
            (("+601234567",), False),
        ],
    ),
    "Valid Singapore mobile MSISDN": (
        ["msisdn"],
        [
            (("6591234567",), True),
            (("+6591234567",), False),
            (("6561234567",), False),
        ],
    ),
    "Valid Singapore IMSI": (
        ["imsi"],
        [
            (("525011234567890",), True),
            (("52501123456789",), False),
            (("310150123456789",), False),
        ],
    ),
    "Singapore public officer email domain": (
        ["email"],
        [
            (("tan_ah_kow@mom.gov.sg",), True),
            (("a@gov.sg",), True),
            (("a@tech.gov.sg",), True),
            (("A@MOM.GOV.SG",), True),
            (("a@gmail.com",), False),
            (("a@gov.sg.evil.com",), False),
            (("a@notgov.sg",), False),
        ],
    ),
    "Valid Singapore postal code": (
        ["postal_code"],
        [
            (("018956",), True),
            (("18956",), False),
            (("0189567",), False),
            (("S018956",), False),
        ],
    ),
    "Valid Singapore postal sector": (
        ["postal_code"],
        [
            (("018956",), True),
            (("738099",), True),
            (("828761",), True),
            (("758099",), True),
            (("748123",), False),
            (("830123",), False),
            (("000123",), False),
        ],
    ),
    "Valid Singapore postal district": (
        ["district"],
        [
            (("1",), True),
            (("01",), True),
            (("D01",), True),
            (("d28",), True),
            (("19",), True),
            (("0",), False),
            (("29",), False),
            (("D29",), False),
            (("00",), False),
            (("100",), False),
        ],
    ),
    "Singapore postal code must match postal district": (
        ["postal_code", "district"],
        [
            (("018956", "1"), True),
            (("018956", "D01"), True),
            (("238859", "9"), True),
            (("819663", "17"), True),
            (("828761", "19"), True),
            (("748123", "25"), True),
            (("098585", "04"), True),
            ((None, "5"), True),
            (("238859", "10"), False),
            (("819663", "19"), False),
            (("098585", "2"), False),
        ],
    ),
    "Valid Singapore planning area": (
        ["planning_area"],
        [
            (("Ang Mo Kio",), True),
            (("ANG MO KIO",), True),
            (("North-Eastern Islands",), True),
            (("Ang Mo Kio Ave 3",), False),
            (("Jurong",), False),
        ],
    ),
    "Valid Singapore region": (
        ["region"],
        [
            (("North-East Region",), True),
            (("central",), True),
            (("WEST REGION",), True),
            (("Northeast",), False),
        ],
    ),
    "Valid Singapore HDB town": (
        ["town"],
        [
            (("KALLANG/WHAMPOA",), True),
            (("Tengah",), True),
            (("Kallang",), False),
            (("Lim Chu Kang",), False),
        ],
    ),
    "Valid Singapore HDB flat type": (
        ["flat_type"],
        [
            (("4 ROOM",), True),
            (("Executive",), True),
            (("MULTI-GENERATION",), True),
            (("4-room",), False),
        ],
    ),
    "Valid Singapore block number": (
        ["block"],
        [
            (("123",), True),
            (("123A",), True),
            (("5",), True),
            (("1234",), True),
            (("12345",), False),
            (("A12",), False),
        ],
    ),
    "Valid Singapore unit number": (
        ["unit"],
        [
            (("#05-123",), True),
            (("05-123",), True),
            (("#B1-01",), True),
            (("#01-01A",), True),
            (("#12-1234",), True),
            (("#05",), False),
            (("5-",), False),
            (("#05/123",), False),
        ],
    ),
    "Coordinates must be within Singapore": (
        ["lat", "lon"],
        [
            ((N("1.3521"), N("103.8198")), True),
            ((N("1.4705"), N("103.786")), True),
            ((N("1.3302"), N("104.4053")), True),
            ((N("1.1597"), N("103.7406")), True),
            ((N("1.29"), N("103.0")), False),
            ((N("3.139"), N("101.6869")), False),
        ],
    ),
    "Country must be Singapore": (
        ["country"],
        [
            (("SG",), True),
            (("sgp",), True),
            (("Singapore",), True),
            (("Republic of Singapore",), True),
            (("MY",), False),
        ],
    ),
    "Valid Singapore UEN format": (
        ["uen"],
        [
            (("00192200M",), True),
            (("197401143C",), True),
            (("S16FC0121D",), True),
            (("t01fc6132d",), True),
            (("1974011430",), False),
            (("A16FC0121D",), False),
            (("S16F0121D",), False),
        ],
    ),
    "Valid Singapore UEN check letter": (
        ["uen"],
        [
            (("00192200M",), True),
            (("197401143C",), True),
            (("S16FC0121D",), True),
            (("T01FC6132D",), True),
            ((None,), True),
            (("00192200A",), False),
            (("S16ZZ0121D",), False),
        ],
    ),
    "Valid Singapore GST registration number format": (
        ["gst_reg_no"],
        [
            (("M90367213A",), True),
            (("M2-1234567-8",), True),
            (("MR-8500012-3",), True),
            (("200312345A",), True),
            (("GST123",), False),
            (("M2-12345-8",), False),
        ],
    ),
    "Valid Singapore SSIC code": (
        ["code"],
        [(("62011",), True), (("25121",), True), (("6201",), False), (("62011A",), False)],
    ),
    "Valid Singapore bank code": (["bank_code"], [(("7171",), True), (("717",), False), (("71710",), False)]),
    "Valid Singapore bank branch code": (["branch_code"], [(("081",), True), (("81",), False)]),
    "Valid Singapore bank SWIFT code": (
        ["swift"],
        [
            (("DBSSSGSG",), True),
            (("OCBCSGSGXXX",), True),
            (("UOVBSGSG",), True),
            (("DBSSMYKL",), False),
            (("DBSSSGS",), False),
        ],
    ),
    "Valid Singapore vehicle plate format": (
        ["plate"],
        [
            (("SBS9889U",), True),
            (("SBS 9889 U",), True),
            (("sjj1234z",), True),
            (("E23A",), True),
            (("SBS0889U",), False),
            (("SBS9889F",), False),
            (("SBSA9889U",), False),
            (("SBS98890U",), False),
        ],
    ),
    "Valid Singapore vehicle plate check letter": (
        ["plate"],
        [
            (("SBS9889U",), True),
            (("SBS 9889 U",), True),
            (("sbs9889u",), True),
            ((None,), True),
            (("SBS9889A",), False),
            (("SBS0889U",), False),
        ],
    ),
    "Currency must be SGD": (["currency"], [(("SGD",), True), (("sgd",), True), (("USD",), False)]),
    "Singapore GST rate must match transaction date": (
        ["gst_rate", "txn_date"],
        [
            ((N("0.09"), D(2024, 2, 1)), True),
            ((N("9"), D(2024, 2, 1)), True),
            ((N("0.08"), D(2023, 6, 30)), True),
            ((N("8.0"), D(2023, 12, 31)), True),
            ((N("0.07"), D(2022, 12, 31)), True),
            ((N("0.07"), D(2007, 7, 1)), True),
            ((N("0.05"), D(2007, 6, 30)), True),
            ((N("0.04"), D(2003, 5, 5)), True),
            ((N("0.03"), D(1994, 4, 1)), True),
            ((N("0.09"), D(2026, 10, 19)), True),
            ((N("0.08"), D(2024, 2, 1)), False),
            ((N("0.09"), D(2023, 12, 31)), False),
            ((N("7"), D(2023, 1, 1)), False),
            ((N("0.05"), D(2007, 7, 1)), False),
        ],
    ),
    "Singapore GST amount must match net amount": (
        ["gst_amount", "net_amount", "txn_date"],
        [
            ((N("9.00"), N("100.00"), D(2024, 1, 1)), True),
            ((N("8.00"), N("100.00"), D(2023, 12, 31)), True),
            ((N("3.00"), N("33.33"), D(2024, 3, 1)), True),
            ((N("9.01"), N("100.00"), D(2024, 1, 1)), True),
            ((N("8.00"), N("100.00"), D(2024, 1, 1)), False),
            ((N("9.02"), N("100.00"), D(2024, 1, 1)), False),
        ],
    ),
    "Gross amount must equal net amount plus GST": (
        ["gross_amount", "net_amount", "gst_amount"],
        [
            ((N("109.00"), N("100.00"), N("9.00")), True),
            ((N("110.00"), N("100.00"), N("9.00")), False),
        ],
    ),
    "FAST transfer must be within the S$200,000 limit": (
        ["amount"],
        [
            ((N("200000"),), True),
            ((N("150.50"),), True),
            ((N("200000.01"),), False),
            ((N("0"),), False),
            ((N("-5"),), False),
        ],
    ),
    "Valid Singapore date format": (
        ["date"],
        [
            (("31/12/2024",), True),
            (("29/02/2024",), True),
            ((None,), True),
            (("29/02/2023",), False),
            (("2024-12-31",), False),
            (("12/31/2024",), False),
            (("31/12/24",), False),
        ],
    ),
    "Valid Singapore date-time format": (
        ["ts"],
        [
            (("31/12/2024 23:59:59",), True),
            (("31/12/2024 24:00:00",), False),
            (("31/12/2024",), False),
        ],
    ),
    "Singapore government financial year must match date": (
        ["fy_label", "record_date"],
        [
            (("FY2024", D(2024, 4, 1)), True),
            (("FY2024", D(2025, 3, 31)), True),
            (("fy 2025", D(2025, 4, 1)), True),
            (("FY2024", D(2024, 3, 31)), False),
            (("FY24", D(2024, 5, 1)), False),
        ],
    ),
    "Valid Singapore time zone": (
        ["time_zone"],
        [
            (("Asia/Singapore",), True),
            (("SGT",), True),
            (("+08:00",), True),
            (("Asia/Kuala_Lumpur",), False),
        ],
    ),
    "Valid Singapore Government security classification": (
        ["classification"],
        [
            (("Official (Open)",), True),
            (("RESTRICTED",), True),
            (("Confidential (Cloud-Eligible)",), True),
            (("Top Secret",), True),
            (("Internal",), False),
        ],
    ),
    "Valid Singapore Government sensitivity label": (
        ["sensitivity"],
        [
            (("Sensitive High",), True),
            (("non-sensitive",), True),
            (("SENSITIVE NORMAL",), True),
            (("Highly Sensitive",), False),
        ],
    ),
}

# Quoted is_in_list rules of the other regions: a value in the list and one not in it.
LIST_CASES = {
    "Valid ISO-2 country code": (["country"], [(("SG",), True), (("NO",), True), (("ZZ",), False)]),
    "Valid ISO-3 country code": (["country"], [(("SGP",), True), (("ZZZ",), False)]),
    "Valid US state code": (["state"], [(("CA",), True), (("XX",), False)]),
    "Valid Canadian province code": (["province"], [(("ON",), True), (("XX",), False)]),
    "Valid Australian state code": (["state"], [(("NSW",), True), (("XYZ",), False)]),
    "Valid ISO-639 language code": (["language"], [(("en",), True), (("no",), True), (("zz",), False)]),
    "Valid continent code": (["continent"], [(("AS",), True), (("XX",), False)]),
    "Valid FHIR administrative gender": (["gender"], [(("female",), True), (("f",), False)]),
    "Valid blood type": (["blood_type"], [(("AB+",), True), (("O-",), True), (("C+",), False)]),
    "Valid day-of-week name": (["day"], [(("Monday",), True), (("Mon",), False)]),
    "Valid month name": (["month"], [(("March",), True), (("Mar",), False)]),
    "Valid ISO-4217 currency code": (["currency"], [(("SGD",), True), (("XXX",), False)]),
    "Valid numeric currency code": (["currency_code"], [(("702",), True), (("008",), True), (("8",), False)]),
}


def test_every_sg_rule_has_cases():
    assert len(SG_RULES) >= 50
    assert set(SG_RULES) == set(CASES), set(SG_RULES) ^ set(CASES)
    assert set(LIST_RULES) == set(LIST_CASES), set(LIST_RULES) ^ set(LIST_CASES)


def test_sg_rules_are_tagged_and_dated():
    for name in SG_RULES:
        rule = RULES[name]
        assert rule["regions"] == ["apac", "singapore"], name
        assert isinstance(rule["added_on"], dt.date), name


def test_every_list_value_is_a_quoted_literal():
    for name, rule in RULES.items():
        if rule["check"]["function"] == "is_in_list":
            for value in rule["check"]["arguments"]["allowed"]:
                assert isinstance(value, str) and value.startswith("'") and value.endswith("'"), (name, value)


def test_reference_algorithms_agree_with_published_examples():
    for good in ["S1234567D", "S0000001I", "S6995241J", "T8890856I", "F8234009L", "G1166318X", "M1134985K"]:
        assert nric_ok(good), good
    assert not nric_ok("S1234567A")
    assert plate_ok("SBS9889U")
    for good in ["00192200M", "197401143C", "S16FC0121D", "T01FC6132D"]:
        assert uen_ok(good), good


@pytest.mark.parametrize("name", sorted(CASES))
def test_sg_rule_cases(engine, name):
    columns, cases = CASES[name]
    got = run_rule(engine, name, columns, [row for row, _ in cases])
    wrong = [(row, want) for (row, want), g in zip(cases, got, strict=True) if g != want]
    assert not wrong, f"{name}: wrong result for {wrong}"


@pytest.mark.parametrize("name", sorted(LIST_CASES))
def test_quoted_list_rule_cases(engine, name):
    columns, cases = LIST_CASES[name]
    got = run_rule(engine, name, columns, [row for row, _ in cases])
    wrong = [(row, want) for (row, want), g in zip(cases, got, strict=True) if g != want]
    assert not wrong, f"{name}: wrong result for {wrong}"


@pytest.mark.parametrize(
    ("name", "column", "make", "reference"),
    [
        ("Valid Singapore NRIC/FIN check letter", "nric", _rand_nric, nric_ok),
        ("Valid Singapore citizen or PR NRIC", "nric", _rand_nric, lambda v: nric_ok(v, "ST")),
        ("Valid Singapore FIN for foreigners", "fin", _rand_nric, lambda v: nric_ok(v, "FGM")),
        ("Valid Singapore UEN check letter", "uen", _rand_uen, uen_ok),
        ("Valid Singapore vehicle plate check letter", "plate", _rand_plate, plate_ok),
    ],
)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_checksum_rules_match_reference(engine, name, column, make, reference, seed):
    rng = random.Random(f"{name}-{seed}")  # noqa: S311  # nosec B311 - test data, not security
    values = list(dict.fromkeys(make(rng) for _ in range(1500)))
    got = run_rule(engine, name, [column], [(v,) for v in values])
    want = [reference(v) for v in values]
    assert 0.05 < sum(want) / len(want) < 0.95, "the sample needs both good and bad values"
    wrong = [v for v, g, w in zip(values, got, want, strict=True) if g != w]
    assert not wrong, f"{name}: {len(wrong)} values differ from the reference, for example {wrong[:5]}"


def test_postal_district_rule_matches_table_for_every_sector(engine):
    table = {
        1: "01-06",
        2: "07-08",
        3: "14-16",
        4: "09-10",
        5: "11-13",
        6: "17",
        7: "18-19",
        8: "20-21",
        9: "22-23",
        10: "24-27",
        11: "28-30",
        12: "31-33",
        13: "34-37",
        14: "38-41",
        15: "42-45",
        16: "46-48",
        17: "49-50,81",
        18: "51-52",
        19: "53-55,82",
        20: "56-57",
        21: "58-59",
        22: "60-64",
        23: "65-68",
        24: "69-71",
        25: "72-73",
        26: "77-78",
        27: "75-76",
        28: "79-80",
    }
    sector_district = {}
    for district, spec in table.items():
        for part in spec.split(","):
            lo, _, hi = part.partition("-")
            for s in range(int(lo), int(hi or lo) + 1):
                assert s not in sector_district, s
                sector_district[s] = district
    assert sorted(sector_district) == [s for s in range(1, 83) if s != 74]
    rows, want = [], []
    for s in range(100):
        for district in (1, 9, 17, 19, 28, sector_district.get(s, 1)):
            rows.append((f"{s:02d}1234", str(district)))
            want.append(s not in sector_district or sector_district[s] == district)
    got = run_rule(engine, "Singapore postal code must match postal district", ["postal_code", "district"], rows)
    wrong = [r for r, g, w in zip(rows, got, want, strict=True) if g != w]
    assert not wrong, wrong[:10]
