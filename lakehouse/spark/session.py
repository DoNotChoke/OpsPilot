"""How a job reaches the lakehouse: the catalog of tables, and the files of the generator."""

import os
from collections.abc import Mapping

from pyspark.sql import Column, DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql.types import StructType

CATALOG = "lake"
LANDING = "s3a://landing"
SCALE = float(
    os.environ.get("GENERATOR_SCALE", "0.1")
)  # the generator makes this share of requests


def always() -> dict[str, str]:
    """What holds for tests and the cluster alike."""
    return {
        "spark.sql.extensions": "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
        f"spark.sql.catalog.{CATALOG}": "org.apache.iceberg.spark.SparkCatalog",
        "spark.sql.session.timeZone": "UTC",
        "spark.sql.mapKeyDedupPolicy": "LAST_WIN",  # a span may name an attribute twice
        "spark.sql.shuffle.partitions": "8",  # one machine, and a day has a few hundred MB
        "spark.ui.enabled": "false",
        "spark.sql.execution.pythonUDF.arrow.enabled": "false",  # needs a large library
    }


def cluster(env: Mapping[str, str]) -> dict[str, str]:
    """Lakekeeper and S3. The keys are in the environment, where both libraries look for them."""
    catalog, s3 = f"spark.sql.catalog.{CATALOG}", env["S3_ENDPOINT_URL"]
    return {
        f"{catalog}.type": "rest",
        f"{catalog}.uri": env["CATALOG_URL"],
        f"{catalog}.warehouse": CATALOG,
        f"{catalog}.io-impl": "org.apache.iceberg.aws.s3.S3FileIO",
        f"{catalog}.s3.endpoint": s3,
        f"{catalog}.s3.path-style-access": "true",
        "spark.hadoop.fs.s3a.endpoint": s3,
        "spark.hadoop.fs.s3a.endpoint.region": env["AWS_REGION"],
        "spark.hadoop.fs.s3a.path.style.access": "true",
    }


def start(settings: Mapping[str, str] | None = None) -> SparkSession:
    """A session. spark-submit says where it runs, so that jobs do not depend on it."""
    builder = SparkSession.builder.appName("opspilot")
    for key, value in {
        **always(),
        **(cluster(os.environ) if settings is None else settings),
    }.items():
        builder = builder.config(key, value)
    return builder.getOrCreate()


def ensure(spark: SparkSession, table: str, columns: str, partitions: str = "") -> None:
    """Create a table if it is not there yet, and add columns that came later."""
    spark.sql(f"CREATE NAMESPACE IF NOT EXISTS {table.rpartition('.')[0]}")
    partitioned = f"PARTITIONED BY ({partitions})" if partitions else ""
    spark.sql(f"""
        CREATE TABLE IF NOT EXISTS {table} ({columns}) USING iceberg {partitioned}
        TBLPROPERTIES ('write.distribution-mode' = 'none')
    """)
    known = set(spark.table(table).columns)
    wanted = StructType.fromDDL(columns)
    assert isinstance(wanted, StructType)
    for field in wanted.fields:
        if field.name not in known:
            kind = field.dataType.simpleString()
            spark.sql(f"ALTER TABLE {table} ADD COLUMN {field.name} {kind}")


def replace(rows: DataFrame, table: str, **partition: str) -> None:
    """Put rows in the place of a partition, in one step. So a job can always run again."""
    condition = F.lit(True)
    for column, value in partition.items():
        condition = condition & (F.col(column) == value)
    rows.writeTo(table).overwrite(condition)


def real_requests(count: str) -> Column:
    """A number of requests as the real shop would have it. Needs the column `source`."""
    return F.expr(f"CAST(round(if(source = 'generator', {count} / {SCALE}D, {count})) AS BIGINT)")
