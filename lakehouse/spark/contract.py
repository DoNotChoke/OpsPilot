"""The contract check as a Spark column."""

from pyspark.sql import Column
from pyspark.sql import functions as F

from services.common.contracts import problem


def problem_in(topic: str) -> Column:
    """Why the message in the column `message` breaks its contract, or NULL."""
    check = F.udf(lambda message: problem(topic, message), "string")
    return check.asNondeterministic()("message")  # or Spark runs it once per use of the column
