CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS sensor_readings (
    time        TIMESTAMPTZ      NOT NULL,
    sensor_id   TEXT             NOT NULL,
    entity_id   TEXT             NOT NULL,
    metric      TEXT             NOT NULL,
    value       DOUBLE PRECISION,
    quality     TEXT             NOT NULL DEFAULT 'good'
);

SELECT create_hypertable('sensor_readings', 'time', if_not_exists => TRUE);