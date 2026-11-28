-- SPDX-License-Identifier: Apache-2.0
SELECT 1/(count(*) = 3)::int FROM pg_extension WHERE extname IN ('postgis', 'pgrouting', 'uuid-ossp');
SELECT mrid, cim_class, attrs, routing_id FROM conducting_equipment WHERE false;
SELECT mrid, connectivity_node_mrid, sequence_number, phases FROM terminal WHERE false;
SELECT id, source, target, grid_tier FROM network_edges WHERE false;
