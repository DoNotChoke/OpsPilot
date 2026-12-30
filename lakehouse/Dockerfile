# The Spark jobs. Spark's own image has Python 3.10, so only Java and Spark are taken from it.
FROM python:3.12.16-slim-trixie
COPY --from=apache/spark:4.1.4-java21-python3 /opt/java/openjdk /opt/java/openjdk
COPY --from=apache/spark:4.1.4-java21-python3 /opt/spark /opt/spark

ARG MAVEN=https://repo1.maven.org/maven2
# Iceberg tables, and their files in S3.
ADD --chmod=644 --checksum=sha256:3123c3798af642dd537230923548e013ef41cc28b6626e5225808cf5670a0f82 \
    $MAVEN/org/apache/iceberg/iceberg-spark-runtime-4.1_2.13/1.12.0/iceberg-spark-runtime-4.1_2.13-1.12.0.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    $MAVEN/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/spark/jars/
# s3a:// for the files of the generator. Two parts of the AWS SDK are enough; all of it is 600 MB.
ADD --chmod=644 --checksum=sha256:d2d24e6b715b5656b9d238bf13b6682a07e2004dd36aad74a73aeb854319f4d9 \
    $MAVEN/org/apache/hadoop/hadoop-aws/3.4.2/hadoop-aws-3.4.2.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:7bef0ea4efd5e0860bab63e08317040951edb51b72a5be734284c28b8324ab87 \
    $MAVEN/software/amazon/awssdk/s3-transfer-manager/2.54.17/s3-transfer-manager-2.54.17.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:0b00ae3d55c3d1213ca47b5651dc4c2a0080fc9b6192dde3d53c3da6c1811bcb \
    $MAVEN/software/amazon/awssdk/apache-client/2.54.17/apache-client-2.54.17.jar /opt/spark/jars/

# Kafka.
ADD --chmod=644 --checksum=sha256:94f9514f64b319aa31c3b2061bf2fb75700f82e14845fda71337a13696855710 \
    $MAVEN/org/apache/spark/spark-sql-kafka-0-10_2.13/4.1.4/spark-sql-kafka-0-10_2.13-4.1.4.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:b641257bf720279865206a9cd8d69691c8004bc18e653829c6e1aa1d748c6716 \
    $MAVEN/org/apache/spark/spark-token-provider-kafka-0-10_2.13/4.1.4/spark-token-provider-kafka-0-10_2.13-4.1.4.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:7568b998572d256f0b7bc0afdc1b7a2588b8b08415c62ce314c864a6851ae9d9 \
    $MAVEN/org/apache/kafka/kafka-clients/3.9.1/kafka-clients-3.9.1.jar /opt/spark/jars/
ADD --chmod=644 --checksum=sha256:5273c8bc8c0dca2211175c0d27efbd7228efae99689aac001a8e1ef8e872e9ef \
    $MAVEN/org/apache/commons/commons-pool2/2.12.1/commons-pool2-2.12.1.jar /opt/spark/jars/
# Checks messages against contracts/.
RUN echo "fastjsonschema==2.22.3 --hash=sha256:f670b443830b75aca3f00b75949efa20f4b2a80302ec7a21505c28dd54cffd43" > /tmp/r.txt \
    && pip install --no-cache-dir --no-deps --require-hashes -r /tmp/r.txt && rm /tmp/r.txt

ENV JAVA_HOME=/opt/java/openjdk SPARK_HOME=/opt/spark PYTHONPATH=/app HOME=/tmp \
    PATH=/opt/spark/bin:/opt/java/openjdk/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN useradd --uid 185 --home-dir /tmp --no-create-home spark
WORKDIR /app
COPY contracts contracts
COPY services/common/templates.py services/common/contracts.py services/common/requests.py services/common/
COPY services/alert_bridge/grouping.py services/alert_bridge/
COPY lakehouse/spark lakehouse/spark
COPY lakehouse/spark/log4j2.properties /opt/spark/conf/
USER 185
ENTRYPOINT ["spark-submit"]
CMD ["--version"]
