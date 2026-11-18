-- Kilnworks demo data: 6 new applicants arrive one day later. Synthetic data only.
-- Use it to show "New rows by column" (ingested_at): the next landing run reads these 6 rows only.
-- Planted errors: CGO00082 has no nric (error). CGO00085 has an unknown residency status (error).
-- Run: bash demo-data/load.sh <profile> demo-data/increments/02_new_applicants.sql

INSERT INTO community_grants.bronze.applicants
  (applicant_id, full_name, nric, residency_status, date_of_birth, postal_code, phone, email,
   applied_date, requested_amount, ingested_at)
VALUES
  ('CGO00081', 'Wei Ming Tan',  'S2045173J', 'Citizen',            DATE'1984-03-12', '520145', '+65 91234567', 'wei.ming.tan81@example.com',  DATE'2026-10-19', 1200.00, TIMESTAMP'2026-10-19 08:00:01'),
  ('CGO00082', 'Hui Ling Lim',  NULL,        'Citizen',            DATE'1990-07-02', '310088', '+65 82345678', 'hui.ling.lim82@example.com',  DATE'2026-10-19',  800.00, TIMESTAMP'2026-10-19 08:00:02'),
  ('CGO00083', 'Arjun Nair',    'T0312458B', 'Permanent Resident', DATE'2003-11-20', '640321', '+65 93456789', 'arjun.nair83@example.com',    DATE'2026-10-19', 2500.00, TIMESTAMP'2026-10-19 08:00:03'),
  ('CGO00084', 'Siti Rahman',   'S1876543D', 'Citizen',            DATE'1978-01-30', '750210', '+65 64567890', 'siti.rahman84@example.com',   DATE'2026-10-19',  950.00, TIMESTAMP'2026-10-19 08:00:04'),
  ('CGO00085', 'Daniel Koh',    'G5123456K', 'Visitor',            DATE'1995-05-05', '238801', '+65 85678901', 'daniel.koh85@example.com',    DATE'2026-10-19', 3000.00, TIMESTAMP'2026-10-19 08:00:05'),
  ('CGO00086', 'Grace Teo',     'S2298765H', 'Citizen',            DATE'1988-09-14', '460077', '+65 96789012', 'grace.teo86@example.com',     DATE'2026-10-19', 1750.00, TIMESTAMP'2026-10-19 08:00:06');

SELECT count(*) AS rows_now FROM community_grants.bronze.applicants;
