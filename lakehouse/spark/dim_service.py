"""Every version of a service: who owned it, and from when until when (SCD2).

The table is made from all changes each time. So a change that arrives late, or twice, needs no
special care. T54 takes the changes from the ITSM database instead of the file.
"""

from datetime import date
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from lakehouse.spark.session import ensure, replace

DIM_SERVICE = "lake.silver.dim_service"
CATALOGUE = Path(__file__).with_name("services.jsonl")
CHANGE = "service string, owner string, at timestamp"
COLUMNS = """
    service string, owner string COMMENT 'Team',
    valid_from timestamp, valid_to timestamp COMMENT 'First moment after it; NULL: still valid'
"""


def changes_in(spark: SparkSession, path: Path) -> DataFrame:
    """The changes in a file. A line that cannot be read stops the job."""
    return spark.read.schema(CHANGE).option("mode", "FAILFAST").json(path.resolve().as_uri())


def versions(changes: DataFrame) -> DataFrame:
    """One row per time with the same owner. A change to no owner ends the service."""
    in_order = Window.partitionBy("service").orderBy("at")
    owner = F.col("owner")
    return (
        changes.groupBy("service", "at")
        .agg(F.max("owner").alias("owner"))  # repeated, or two at once: always the same one
        .withColumn("before", F.lag("owner").over(in_order))
        .where(~owner.eqNullSafe(F.col("before")))
        .select("service", "owner", "at", F.lead("at").over(in_order).alias("valid_to"))
        .where(owner.isNotNull())
        .select("service", "owner", F.col("at").alias("valid_from"), "valid_to")
    )


def fill(spark: SparkSession, changes: DataFrame) -> dict[str, int]:
    """Put the history in the place of the old one, in one step."""
    ensure(spark, DIM_SERVICE, COLUMNS)
    replace(
        versions(changes).coalesce(1).sortWithinPartitions("service", "valid_from"), DIM_SERVICE
    )
    [found] = (
        spark.table(DIM_SERVICE)
        .agg(F.countDistinct("service").alias("services"), F.count("*").alias("versions"))
        .collect()
    )
    return {"services": found.services, "versions": found.versions}


def dim_service(spark: SparkSession, _: date) -> dict[str, int]:
    """All days at once."""
    return fill(spark, changes_in(spark, CATALOGUE))
