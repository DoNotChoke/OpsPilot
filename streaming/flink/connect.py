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
