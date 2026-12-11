-- SPDX-License-Identifier: Apache-2.0
-- Verify opendss_cim:protection
SELECT device_mrid, equipment_mrid, device_type, interrupt_rating_a, pickup_a, curve_id FROM protection_device WHERE false;
SELECT curve_id, kind, points, params FROM tcc_curve WHERE false;
