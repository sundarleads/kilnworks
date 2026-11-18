-- Kilnworks demo data: Community Grants Office (fictional). Synthetic data only.
-- Creates the catalog, the bronze/silver/quarantine schemas and 80 synthetic applicants.
-- ingested_at is the load time. The Kilnworks landing pipeline uses it to find new rows.
-- ID values are random NRIC-like strings. They are not real identity numbers.
-- Planted errors (for the data quality demo):
--   every 17th row: nric is NULL                 (error rule)
--   every 23rd row: nric has a bad format        (error rule)
--   every 19th row: applied_date is NULL         (warn rule)
--   every 29th row: postal_code has 5 digits     (Singapore pack)
--   every 31st row: phone starts with 5          (Singapore pack)
--   every 37th row: residency_status does not match the ID prefix (Singapore pack)

CREATE CATALOG IF NOT EXISTS community_grants
  COMMENT 'Community Grants Office (fictional). Synthetic demo data for Kilnworks';

CREATE SCHEMA IF NOT EXISTS community_grants.bronze COMMENT 'Raw data as received';
CREATE SCHEMA IF NOT EXISTS community_grants.silver COMMENT 'Rows that passed the approved rules (written by Kilnworks)';
CREATE SCHEMA IF NOT EXISTS community_grants.quarantine COMMENT 'Rows that failed the approved rules, with reasons (written by Kilnworks)';

CREATE OR REPLACE TABLE community_grants.bronze.applicants
COMMENT 'Grant applicants (synthetic, fictional agency)'
AS
WITH base AS (
  SELECT
    id,
    element_at(array('S','T','S','T','F','G'), cast(id % 6 AS INT) + 1) AS prefix,
    element_at(array('Tan','Lim','Lee','Ng','Ong','Wong','Goh','Chua','Koh','Teo',
                     'Kumar','Raj','Pillai','Nair','Ahmad','Ismail','Rahman','Hassan'),
               cast(id % 18 AS INT) + 1) AS last_name,
    element_at(array('Wei Ming','Hui Ling','Jun Jie','Mei Ling','Siti','Nurul','Arjun',
                     'Priya','Daniel','Grace','Farid','Aisyah','Kai Xuan','Shu Fen'),
               cast((id * 7) % 14 AS INT) + 1) AS first_name
  FROM range(1, 81) AS r(id)
)
SELECT
  concat('CGO', lpad(cast(id AS STRING), 5, '0')) AS applicant_id,
  concat(first_name, ' ', last_name) AS full_name,
  CASE
    WHEN id % 17 = 0 THEN NULL
    WHEN id % 23 = 0 THEN concat(prefix, '12345')
    ELSE concat(prefix,
                lpad(cast((id * 104729) % 9999999 AS STRING), 7, '0'),
                substr('ABCDEFGHIZJKLMNPQRTUWX', cast(id % 22 AS INT) + 1, 1))
  END AS nric,
  CASE
    WHEN id % 37 = 0 THEN 'Foreigner'
    WHEN prefix IN ('S', 'T') AND id % 5 = 0 THEN 'Permanent Resident'
    WHEN prefix IN ('S', 'T') THEN 'Citizen'
    ELSE 'Foreigner'
  END AS residency_status,
  date_add(DATE'1960-01-01', cast((id * 2311) % 18000 AS INT)) AS date_of_birth,
  CASE
    WHEN id % 29 = 0 THEN lpad(cast((id * 977) % 99999 AS STRING), 5, '0')
    ELSE concat(lpad(cast(10 + (id * 13) % 70 AS STRING), 2, '0'),
                lpad(cast((id * 389) % 9999 AS STRING), 4, '0'))
  END AS postal_code,
  CASE
    WHEN id % 31 = 0 THEN concat('+65 5', lpad(cast((id * 7919) % 9999999 AS STRING), 7, '0'))
    ELSE concat('+65 ', element_at(array('8','9','6'), cast(id % 3 AS INT) + 1),
                lpad(cast((id * 7919) % 9999999 AS STRING), 7, '0'))
  END AS phone,
  concat(lower(replace(first_name, ' ', '.')), '.', lower(last_name), id, '@example.com') AS email,
  CASE
    WHEN id % 19 = 0 THEN NULL
    ELSE date_add(DATE'2026-01-05', cast((id * 3) % 270 AS INT))
  END AS applied_date,
  cast(500 + (id * 37) % 4500 AS DECIMAL(10, 2)) AS requested_amount,
  timestampadd(SECOND, id, TIMESTAMP'2026-10-18 08:00:00') AS ingested_at
FROM base;

SELECT count(*) AS rows_loaded FROM community_grants.bronze.applicants;
