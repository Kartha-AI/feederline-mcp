-- SPDX-License-Identifier: Apache-2.0
-- Revert opendss_cim:protection
BEGIN;
DROP TABLE protection_device;
DROP TABLE tcc_curve;
COMMIT;
