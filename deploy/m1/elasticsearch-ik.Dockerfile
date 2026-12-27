FROM docker.elastic.co/elasticsearch/elasticsearch:8.19.26

COPY --chown=1000:0 elasticsearch-analysis-ik-8.19.26.zip /tmp/analysis-ik.zip
RUN bin/elasticsearch-plugin install --batch file:///tmp/analysis-ik.zip \
    && rm /tmp/analysis-ik.zip
