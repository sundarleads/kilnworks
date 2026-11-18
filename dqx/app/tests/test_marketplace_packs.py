import datetime

from databricks.labs.dqx.engine import DQEngine

from databricks_labs_dqx_app.backend.marketplace import loader
from databricks_labs_dqx_app.backend.marketplace.models import VALID_DIMENSIONS, VALID_SEVERITIES


def _validator(checks):
    return DQEngine.validate_checks(checks)


def _all_rules():
    loader.clear_cache()
    packs = loader.load_packs(_validator)
    return packs, [r for p in packs for r in p.rules]


def test_seven_packs_present():
    packs, _ = _all_rules()
    ids = {p.id for p in packs}
    assert ids == {
        "pricing-and-money",
        "contacts-and-people",
        "addresses-and-geo",
        "dates-and-freshness",
        "standard-checks",
        "codes-and-classifications",
        "transactions-and-amounts",
    }


def test_total_rule_count_in_expected_range():
    _, rules = _all_rules()
    # 55 rules of the upstream packs + 50 Singapore rules (Kilnworks, October 2026).
    assert 100 <= len(rules) <= 115, f"expected ~105 rules, got {len(rules)}"


def test_every_rule_validates_and_has_valid_vocab():
    _, rules = _all_rules()
    for r in rules:
        status = DQEngine.validate_checks([r.check])
        assert not status.has_errors, f"{r.rule_key}: {status.to_string()}"
        assert r.dimension in VALID_DIMENSIONS, f"{r.rule_key}: bad dimension {r.dimension}"
        assert r.severity in VALID_SEVERITIES, f"{r.rule_key}: bad severity {r.severity}"


def test_rule_keys_unique():
    _, rules = _all_rules()
    keys = [r.rule_key for r in rules]
    assert len(keys) == len(set(keys)), "duplicate rule_key"


def test_name_and_description_conventions():
    _, rules = _all_rules()
    for r in rules:
        assert r.name and len(r.name) <= 80, f"{r.rule_key}: name empty or >80"
        assert r.name.split()[0].lower() not in {"a", "an", "the"}, f"{r.rule_key}: article"
        desc = r.description.strip()
        assert desc, f"{r.rule_key}: description must not be empty"
        assert desc.endswith("."), f"{r.rule_key}: description must end with a period"
        assert ". " not in desc, f"{r.rule_key}: description must be a single sentence"


def test_tag_values_are_from_taxonomy():
    _, rules = _all_rules()
    ok_ind = {"banking", "retail", "healthcare", "telco", "insurance", "logistics"}
    ok_reg = {
        "global",
        "us",
        "uk",
        "eu",
        "canada",
        "australia",
        "netherlands",
        "germany",
        "france",
        "apac",
        "singapore",
    }
    for r in rules:
        assert set(r.industries) <= ok_ind, f"{r.rule_key}: bad industry {r.industries}"
        assert set(r.regions) <= ok_reg, f"{r.rule_key}: bad region {r.regions}"


def test_is_in_list_values_are_quoted_literals():
    # DQX reads a bare string in ``allowed`` as a column expression, so ``[AL, AK]``
    # fails at run time with UNRESOLVED_COLUMN. Each value must be a quoted literal.
    _, rules = _all_rules()
    for r in rules:
        if r.check["check"]["function"] in {"is_in_list", "is_not_null_and_is_in_list"}:
            for value in r.check["check"]["arguments"]["allowed"]:
                assert isinstance(value, str), f"{r.rule_key}: {value!r} must be a quoted string"
                assert value.startswith("'") and value.endswith("'"), f"{r.rule_key}: {value!r} is not quoted"


def test_singapore_rules_are_tagged_and_dated():
    _, rules = _all_rules()
    sg = [r for r in rules if "singapore" in r.regions]
    assert len(sg) >= 50, f"expected the Singapore rules, got {len(sg)}"
    for r in sg:
        assert r.regions == ["apac", "singapore"], f"{r.rule_key}: regions {r.regions}"
        assert r.added_on is not None, f"{r.rule_key}: added_on is missing"


def test_added_on_is_not_in_the_future():
    _, rules = _all_rules()
    today = datetime.date.today()
    for r in rules:
        assert r.added_on is None or r.added_on <= today, f"{r.rule_key}: added_on {r.added_on} is in the future"
