# The Flink cluster and its jobs. Flink's own image has no Python, so only Java and Flink are taken
# from it.
FROM python:3.12.16-trixie AS python
COPY --from=flink:2.3.1-java21 /opt/java/openjdk /opt/java/openjdk
ENV JAVA_HOME=/opt/java/openjdk
COPY streaming/requirements.txt /tmp/
RUN pip install --no-cache-dir --require-hashes --prefix=/python -r /tmp/requirements.txt
# PyFlink has no wheel for Linux on arm64. Its jars are left out: the same ones are in /opt/flink.
ADD --checksum=sha256:157d4caa78900cd6a55030132534d69ef75979042a16d4478154deb6253c46ad \
    https://files.pythonhosted.org/packages/05/b2/55be094df08ad795601225daca2ab2e12db0189820ac1c83c4258ca6cbc4/apache_flink-2.3.1.tar.gz /tmp/
RUN pip install --no-cache-dir --no-deps --prefix=/python /tmp/apache_flink-2.3.1.tar.gz

FROM python:3.12.16-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends gettext-base libjemalloc2 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/lib/$(uname -m)-linux-gnu/libjemalloc.so.2 /usr/lib/$(uname -m)-linux-gnu/libjemalloc.so \
    && useradd --uid 9999 --home-dir /opt/flink --no-create-home flink
COPY --from=flink:2.3.1-java21 /opt/java/openjdk /opt/java/openjdk
COPY --from=flink:2.3.1-java21 --chown=flink /opt/flink /opt/flink
COPY --from=flink:2.3.1-java21 /docker-entrypoint.sh /
COPY --from=python /python /usr/local

ARG MAVEN=https://repo1.maven.org/maven2
ADD --chmod=644 --checksum=sha256:08630bfc4bf1e82cf8d65fbdb04a97967216fc44acd4215708f9a5256fd2928a \
    $MAVEN/org/apache/flink/flink-sql-connector-kafka/5.1.0-2.3/flink-sql-connector-kafka-5.1.0-2.3.jar /opt/flink/lib/
# Iceberg tables, their files in S3, and the Hadoop classes that Iceberg wants to see.
ADD --chmod=644 --checksum=sha256:c79bbee8792b1115c321e4be99fab3fb36db0bf8fa2bba24b481e6da14416de3 \
    $MAVEN/org/apache/iceberg/iceberg-flink-runtime-2.3/1.12.0/iceberg-flink-runtime-2.3-1.12.0.jar /opt/flink/lib/
ADD --chmod=644 --checksum=sha256:dd7e49ffa4ac9b215bed846581991259e3aec9bb2fa08d6cec029c46cd66d957 \
    $MAVEN/org/apache/iceberg/iceberg-aws-bundle/1.12.0/iceberg-aws-bundle-1.12.0.jar /opt/flink/lib/
ADD --chmod=644 --checksum=sha256:607c0299f4df33013bd0a0f37c8cf255c635bbaddd247b8fec68c210cc17d19f \
    $MAVEN/org/apache/hadoop/hadoop-client-api/3.4.2/hadoop-client-api-3.4.2.jar /opt/flink/lib/
ADD --chmod=644 --checksum=sha256:18d071c7f72f8a946677b398a57af9c7afa2dd41a81023c310f99373fec200b3 \
    $MAVEN/org/apache/hadoop/hadoop-client-runtime/3.4.2/hadoop-client-runtime-3.4.2.jar /opt/flink/lib/
# Checkpoints in S3, and Python in every job. The other S3 plugin (Presto) sets an ACL on each file,
# which SeaweedFS refuses without a further right.
RUN mkdir /opt/flink/plugins/s3 && mv /opt/flink/opt/flink-s3-fs-hadoop-2.3.1.jar /opt/flink/plugins/s3/ \
    && cp /opt/flink/opt/flink-python-2.3.1.jar /opt/flink/lib/ \
    && rm -r /opt/flink/examples /opt/flink/opt/flink-*-fs-*.jar /opt/flink/opt/python

ENV JAVA_HOME=/opt/java/openjdk FLINK_HOME=/opt/flink PYTHONPATH=/app HOME=/tmp \
    PATH=/opt/flink/bin:/opt/java/openjdk/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY contracts contracts
COPY services/common/contracts.py services/common/requests.py services/common/templates.py services/common/
COPY streaming/flink streaming/flink
USER 9999
RUN python -c "import pyflink.fn_execution.coder_impl_fast, pyflink.table"
ENTRYPOINT ["/docker-entrypoint.sh"]
CMD ["help"]
