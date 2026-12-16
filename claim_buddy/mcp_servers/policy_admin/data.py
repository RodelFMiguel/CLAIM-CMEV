"""Schema and synthetic seed data for the policy administration system.

Every person, vehicle and policy here is fictional. The policies cover the claim scenarios
the Claim Buddy design must handle, one each:

  POL-1001  Comprehensive, long-standing, clean record                 straight-through candidate
  POL-1002  Comprehensive, incepted 2026-11-01                         new policy: underwriting referral
  POL-1003  Comprehensive, two claims in the last 12 months            claim frequency: underwriting referral
  POL-1004  Comprehensive, monthly premium unpaid, lapsed 2026-12-01   not in force
  POL-1005  Third party only                                           no own-damage cover
  POL-1006  Comprehensive, named 22-year-old driver licensed 2025      young and inexperienced driver excess
  POL-1007  Comprehensive van on the internal watch list               refer to a human underwriter
  POL-1008  Comprehensive, 2014 hatchback, sum insured SGD 9,000       possible total loss
  POL-1009  Comprehensive, expired 2026-10-31, not renewed             not in force
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    product_code TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    own_damage_cover INTEGER NOT NULL CHECK (own_damage_cover IN (0, 1)),
    young_driver_age_under INTEGER NOT NULL,
    inexperienced_licence_years_under INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS policyholders (
    policyholder_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    contact_channel TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vehicles (
    vehicle_id TEXT PRIMARY KEY,
    registration TEXT NOT NULL UNIQUE,
    make TEXT NOT NULL,
    model TEXT NOT NULL,
    model_year INTEGER NOT NULL,
    vehicle_class TEXT NOT NULL CHECK (vehicle_class IN
        ('hatchback_small', 'sedan_standard', 'suv_crossover', 'van_commercial'))
);
CREATE TABLE IF NOT EXISTS policies (
    policy_number TEXT PRIMARY KEY,
    policyholder_id TEXT NOT NULL REFERENCES policyholders(policyholder_id),
    vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id),
    product_code TEXT NOT NULL REFERENCES products(product_code),
    inception_date TEXT NOT NULL,          -- first ever start; renewals keep it
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'lapsed', 'cancelled', 'expired')),
    status_effective_date TEXT,            -- when a non-active status took effect
    sum_insured_cents INTEGER NOT NULL CHECK (sum_insured_cents >= 0),
    standard_excess_cents INTEGER NOT NULL CHECK (standard_excess_cents >= 0),
    young_driver_excess_cents INTEGER NOT NULL CHECK (young_driver_excess_cents >= 0),
    inexperienced_driver_excess_cents INTEGER NOT NULL CHECK (inexperienced_driver_excess_cents >= 0),
    unnamed_driver_excess_cents INTEGER NOT NULL CHECK (unnamed_driver_excess_cents >= 0),
    ncd_percent INTEGER NOT NULL CHECK (ncd_percent BETWEEN 0 AND 50),
    premium_frequency TEXT NOT NULL CHECK (premium_frequency IN ('annual', 'monthly'))
);
CREATE TABLE IF NOT EXISTS named_drivers (
    policy_number TEXT NOT NULL REFERENCES policies(policy_number),
    driver_name TEXT NOT NULL,
    birth_date TEXT NOT NULL,
    licence_date TEXT NOT NULL,
    relationship TEXT NOT NULL,
    PRIMARY KEY (policy_number, driver_name)
);
CREATE TABLE IF NOT EXISTS premium_instalments (
    policy_number TEXT NOT NULL REFERENCES policies(policy_number),
    due_date TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    paid_date TEXT,
    PRIMARY KEY (policy_number, due_date)
);
CREATE TABLE IF NOT EXISTS claims_history (
    claim_ref TEXT PRIMARY KEY,
    policy_number TEXT NOT NULL REFERENCES policies(policy_number),
    vehicle_registration TEXT NOT NULL,
    loss_date TEXT NOT NULL,
    claim_type TEXT NOT NULL,
    amount_paid_cents INTEGER NOT NULL CHECK (amount_paid_cents >= 0),
    status TEXT NOT NULL CHECK (status IN ('open', 'settled', 'declined', 'withdrawn'))
);
CREATE TABLE IF NOT EXISTS watch_list (
    entity_type TEXT NOT NULL CHECK (entity_type IN ('vehicle', 'policyholder')),
    entity_ref TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    added_date TEXT NOT NULL,
    PRIMARY KEY (entity_type, entity_ref)
);
CREATE TABLE IF NOT EXISTS dataset_info (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

PRODUCTS = [
    ("COMP", "Comprehensive motor", 1, 25, 2),
    ("TPFT", "Third party, fire and theft", 0, 25, 2),
    ("TPO", "Third party only", 0, 25, 2),
]

POLICYHOLDERS = [
    ("PH-001", "Lim Mei Ling", "demo-chat"),
    ("PH-002", "Rahman bin Yusof", "demo-chat"),
    ("PH-003", "Priya Nair", "demo-chat"),
    ("PH-004", "Marcus Teo", "demo-chat"),
    ("PH-005", "Chen Jia Hui", "demo-chat"),
    ("PH-006", "Daniel Wong", "demo-chat"),
    ("PH-007", "Siti Aminah Logistics", "demo-chat"),
    ("PH-008", "Kavitha Raj", "demo-chat"),
    ("PH-009", "Benjamin Koh", "demo-chat"),
]

VEHICLES = [
    ("V-001", "SKP3168L", "Toyota", "Corolla Altis", 2022, "sedan_standard"),
    ("V-002", "SNB2471D", "Honda", "CR-V", 2024, "suv_crossover"),
    ("V-003", "SGX5520K", "Mazda", "3 Hatchback", 2020, "hatchback_small"),
    ("V-004", "SLH8803E", "Kia", "Cerato", 2021, "sedan_standard"),
    ("V-005", "SJA4196B", "Nissan", "Sylphy", 2019, "sedan_standard"),
    ("V-006", "SNE7732H", "Hyundai", "Ioniq 5", 2023, "suv_crossover"),
    ("GV-007", "GBE6610T", "Toyota", "Hiace", 2021, "van_commercial"),
    ("V-008", "SFT1185C", "Honda", "Jazz", 2014, "hatchback_small"),
    ("V-009", "SMQ9044A", "BMW", "320i", 2021, "sedan_standard"),
]

# policy, holder, vehicle, product, inception, start, end, status, status_from, sum insured, excesses
# (standard, young, inexperienced, unnamed), NCD %, premium frequency. Money in SGD.
POLICIES = [
    ("POL-1001", "PH-001", "V-001", "COMP", "2021-03-01", "2026-03-01", "2027-02-28", "active", None,
     85000, 500, 2500, 2500, 2500, 50, "annual"),
    ("POL-1002", "PH-002", "V-002", "COMP", "2026-11-01", "2026-11-01", "2027-10-31", "active", None,
     120000, 750, 2500, 2500, 2500, 0, "annual"),
    ("POL-1003", "PH-003", "V-003", "COMP", "2022-06-15", "2026-06-15", "2027-06-14", "active", None,
     45000, 600, 2500, 2500, 2500, 10, "annual"),
    ("POL-1004", "PH-004", "V-004", "COMP", "2025-08-01", "2026-08-01", "2027-07-31", "lapsed", "2026-12-01",
     70000, 500, 2500, 2500, 2500, 20, "monthly"),
    ("POL-1005", "PH-005", "V-005", "TPO", "2020-01-10", "2026-01-10", "2027-01-09", "active", None,
     0, 0, 0, 0, 0, 30, "annual"),
    ("POL-1006", "PH-006", "V-006", "COMP", "2023-09-20", "2026-09-20", "2027-09-19", "active", None,
     150000, 1000, 2500, 2500, 3000, 30, "annual"),
    ("POL-1007", "PH-007", "GV-007", "COMP", "2022-02-01", "2026-02-01", "2027-01-31", "active", None,
     60000, 1500, 2500, 2500, 2500, 0, "annual"),
    ("POL-1008", "PH-008", "V-008", "COMP", "2016-05-05", "2026-05-05", "2027-05-04", "active", None,
     9000, 500, 2500, 2500, 2500, 50, "annual"),
    ("POL-1009", "PH-009", "V-009", "COMP", "2021-11-01", "2025-11-01", "2026-10-31", "expired", "2026-11-01",
     110000, 800, 2500, 2500, 2500, 40, "annual"),
]

NAMED_DRIVERS = [
    ("POL-1001", "Lim Mei Ling", "1985-04-12", "2006-07-01", "policyholder"),
    ("POL-1001", "Goh Kok Wee", "1983-10-30", "2003-02-14", "spouse"),
    ("POL-1002", "Rahman bin Yusof", "1979-01-22", "1999-05-03", "policyholder"),
    ("POL-1003", "Priya Nair", "1990-08-08", "2012-11-20", "policyholder"),
    ("POL-1004", "Marcus Teo", "1988-12-01", "2009-03-17", "policyholder"),
    ("POL-1005", "Chen Jia Hui", "1975-06-25", "1996-09-09", "policyholder"),
    ("POL-1006", "Daniel Wong", "1970-02-14", "1991-04-01", "policyholder"),
    ("POL-1006", "Ethan Wong", "2004-07-19", "2025-06-30", "child"),
    ("POL-1007", "Faizal Hamid", "1982-03-03", "2004-08-15", "employee"),
    ("POL-1008", "Kavitha Raj", "1968-11-11", "1989-01-30", "policyholder"),
    ("POL-1009", "Benjamin Koh", "1987-05-05", "2008-10-10", "policyholder"),
]

INSTALMENTS = [
    ("POL-1001", "2026-03-01", 168000, "2026-02-20"),
    ("POL-1002", "2026-11-01", 214000, "2026-10-28"),
    ("POL-1003", "2026-06-15", 152000, "2026-06-10"),
    *[("POL-1004", f"2026-{m:02d}-01", 14500, f"2026-{m:02d}-01") for m in range(8, 11)],
    ("POL-1004", "2026-11-01", 14500, None),
    ("POL-1004", "2026-12-01", 14500, None),
    ("POL-1005", "2026-01-10", 68000, "2026-01-05"),
    ("POL-1006", "2026-09-20", 263000, "2026-09-18"),
    ("POL-1007", "2026-02-01", 241000, "2026-01-30"),
    ("POL-1008", "2026-05-05", 91000, "2026-05-02"),
    ("POL-1009", "2025-11-01", 187000, "2025-10-25"),
]

CLAIMS = [
    ("CLM-2024-0311", "POL-1001", "SKP3168L", "2024-09-02", "own_damage", 120000, "settled"),
    ("CLM-2026-0102", "POL-1003", "SGX5520K", "2026-03-10", "own_damage", 185000, "settled"),
    ("CLM-2026-0457", "POL-1003", "SGX5520K", "2026-08-22", "windscreen", 62000, "settled"),
    ("CLM-2025-0890", "POL-1003", "SGX5520K", "2025-07-14", "own_damage", 98000, "settled"),
    ("CLM-2026-0610", "POL-1007", "GBE6610T", "2026-10-05", "own_damage", 0, "declined"),
]

WATCH_LIST = [
    ("vehicle", "GBE6610T", "prior_claim_under_investigation", "2026-10-20"),
]


def initialise_database(path: Path) -> None:
    """Create and seed the database once; an existing database is left as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        if db.execute("SELECT COUNT(*) FROM policies").fetchone()[0]:
            return
        db.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)", PRODUCTS)
        db.executemany("INSERT INTO policyholders VALUES (?, ?, ?)", POLICYHOLDERS)
        db.executemany("INSERT INTO vehicles VALUES (?, ?, ?, ?, ?, ?)", VEHICLES)
        db.executemany(
            "INSERT INTO policies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(*p[:9], *(amount * 100 for amount in p[9:14]), *p[14:]) for p in POLICIES])
        db.executemany("INSERT INTO named_drivers VALUES (?, ?, ?, ?, ?)", NAMED_DRIVERS)
        db.executemany("INSERT INTO premium_instalments VALUES (?, ?, ?, ?)", INSTALMENTS)
        db.executemany("INSERT INTO claims_history VALUES (?, ?, ?, ?, ?, ?, ?)", CLAIMS)
        db.executemany("INSERT INTO watch_list VALUES (?, ?, ?, ?)", WATCH_LIST)
        db.executemany("INSERT INTO dataset_info VALUES (?, ?)",
                       [("synthetic", "true"), ("seed_version", "policy-admin-seed-0.1.0")])
