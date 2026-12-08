-- Totalizer snapshots by municipality on dsp-db.
-- The KPI job refreshes both views CONCURRENTLY at the end of each run.
-- A null municipality is stored as '' so the unique index has no nulls and
-- the Brazil total still includes those properties. L2/L3 filters do not match ''.

CREATE SCHEMA IF NOT EXISTS dsp;

CREATE TABLE IF NOT EXISTS dsp.kpi_measure (
    id                  BIGSERIAL PRIMARY KEY,
    area_of_interest_id VARCHAR(255) NOT NULL
        REFERENCES dsp.area_of_interest (id),
    value               NUMERIC(18, 3) NOT NULL,
    kpi_name            VARCHAR(255) NOT NULL,
    CONSTRAINT uq_kpi_measure_aoi_name
        UNIQUE (area_of_interest_id, kpi_name)
);

CREATE INDEX IF NOT EXISTS idx_kpi_measure_aoi_id ON dsp.kpi_measure (area_of_interest_id);
CREATE INDEX IF NOT EXISTS idx_kpi_measure_name ON dsp.kpi_measure (kpi_name);

CREATE MATERIALIZED VIEW IF NOT EXISTS dsp.mv_aoi_total_by_level3 AS
SELECT
    COALESCE(a.territory_level_3_id, '') AS territory_level_3_id,
    COUNT(1) AS aoi_count,
    COALESCE(SUM(a.area), 0) AS total_area
FROM dsp.area_of_interest a
GROUP BY COALESCE(a.territory_level_3_id, '');

CREATE UNIQUE INDEX IF NOT EXISTS uq_mv_aoi_total_by_level3
    ON dsp.mv_aoi_total_by_level3 (territory_level_3_id);

CREATE MATERIALIZED VIEW IF NOT EXISTS dsp.mv_kpi_total_by_level3 AS
SELECT
    COALESCE(a.territory_level_3_id, '') AS territory_level_3_id,
    k.kpi_name,
    COALESCE(SUM(k.value), 0) AS total
FROM dsp.kpi_measure k
JOIN dsp.area_of_interest a ON a.id = k.area_of_interest_id
GROUP BY COALESCE(a.territory_level_3_id, ''), k.kpi_name;

CREATE UNIQUE INDEX IF NOT EXISTS uq_mv_kpi_total_by_level3
    ON dsp.mv_kpi_total_by_level3 (territory_level_3_id, kpi_name);
