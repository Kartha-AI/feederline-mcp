-- SPDX-License-Identifier: Apache-2.0
-- Deploy opendss_cim:protection
-- Generic protection data for check_protection, modelled on the CIM protection classes (ProtectionEquipment,
-- CurrentRelay, RecloseSequence, Fuse ratings): one row per protective device located on a conducting equipment
-- (a switch, or a line segment for a fuse or recloser not modelled as a switch), and its time-current curves.
BEGIN;

CREATE TABLE tcc_curve (
    curve_id    TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('points', 'ieee', 'iec')),
    axis        TEXT NOT NULL DEFAULT 'multiple' CHECK (axis IN ('amps', 'multiple')),  -- points: x in A or x pickup
    points      JSONB,            -- [[x, seconds], ...] ascending x, for kind = points
    params      JSONB,            -- ieee: {A, B, p, TD}; iec: {k, a, TD}
    description TEXT,
    source      TEXT NOT NULL CHECK (source IN ('utility', 'manufacturer', 'synthetic', 'default')),
    CHECK ((kind = 'points' AND points IS NOT NULL) OR (kind <> 'points' AND params IS NOT NULL))
);

CREATE TABLE protection_device (
    device_mrid         UUID PRIMARY KEY,
    equipment_mrid      UUID NOT NULL REFERENCES conducting_equipment (mrid),
    name                TEXT NOT NULL,
    device_type         TEXT NOT NULL CHECK (device_type IN ('fuse', 'recloser', 'breaker_relay', 'sectionalizer')),
    interrupt_rating_a  NUMERIC(10,1),
    pickup_a            NUMERIC(10,2),
    ground_pickup_a     NUMERIC(10,2),
    curve_id            TEXT REFERENCES tcc_curve (curve_id),     -- relay/recloser slow curve, fuse total clear
    fast_curve_id       TEXT REFERENCES tcc_curve (curve_id),     -- recloser fast curve
    min_melt_curve_id   TEXT REFERENCES tcc_curve (curve_id),     -- fuse minimum melt
    reclose_intervals_s JSONB,                                      -- open intervals before each reclose, seconds
    ct_ratio            NUMERIC(10,2),
    pt_ratio            NUMERIC(10,2),
    directional         BOOLEAN NOT NULL DEFAULT false,
    settings_source     TEXT NOT NULL CHECK (settings_source IN ('utility', 'synthetic')),
    region_code         TEXT NOT NULL,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_protection_device_equipment ON protection_device (equipment_mrid);

ALTER TABLE protection_device ENABLE ROW LEVEL SECURITY;
CREATE POLICY region_isolation ON protection_device USING (region_visible(region_code));
GRANT SELECT ON tcc_curve, protection_device TO study_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON tcc_curve, protection_device TO loader;

COMMIT;
