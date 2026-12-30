"""How a job reaches Kafka and the lakehouse. The S3 key is in the environment."""

from collections.abc import Mapping


def kafka_options(env: Mapping[str, str]) -> str:
    """The options that all tables on Kafka share."""
    return f"'connector' = 'kafka', 'properties.bootstrap.servers' = '{env['KAFKA_SERVERS']}'"


def catalog(env: Mapping[str, str]) -> str:
    """The statement that makes the tables of the lakehouse known as `lake`."""
    return f"""CREATE CATALOG lake WITH ('type' = 'iceberg', 'catalog-type' = 'rest',
        'uri' = '{env["CATALOG_URL"]}', 'warehouse' = 'lake',
        'io-impl' = 'org.apache.iceberg.aws.s3.S3FileIO',
        's3.endpoint' = '{env["S3_ENDPOINT_URL"]}', 's3.path-style-access' = 'true')"""


def table(name: str, prefix: str) -> str:
    """A table of the lakehouse; the prefix of a test ends with a dot, which a name cannot have."""
    return f"lake.gold.{prefix.replace('.', '_')}{name}"


def service_window(env: Mapping[str, str], prefix: str, columns: str) -> str:
    """The statement for the topic to which every job sends its features of a service."""
    return f"""CREATE TEMPORARY TABLE features (
            service STRING, `minute` STRING, job STRING, revision INT, features ROW<{columns}>
        ) WITH ({kafka_options(env)}, 'topic' = '{prefix}features.service_window',
            'key.format' = 'raw', 'key.fields' = 'service', 'value.format' = 'json')"""


def iso(ms: str) -> str:
    """SQL for a time as in the contracts."""
    return f"DATE_FORMAT(TO_TIMESTAMP_LTZ({ms}, 3), 'yyyy-MM-dd''T''HH:mm:ss''Z''')"
