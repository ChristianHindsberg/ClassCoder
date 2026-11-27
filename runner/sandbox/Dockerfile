# The image every student run starts from. The runner adds the real limits at run time
# (read-only root, tmpfs /work, no network, memory, CPU, pids, dropped capabilities).
FROM python:3.12-slim

RUN pip install --no-cache-dir "pytest==8.4.2" \
    && groupadd --gid 10001 sandbox \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /work --shell /usr/sbin/nologin sandbox \
    && mkdir /work && chown sandbox:sandbox /work

COPY bootstrap.py /opt/classcoder/bootstrap.py
RUN chmod 0444 /opt/classcoder/bootstrap.py

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    HOME=/work \
    TMPDIR=/work \
    MPLCONFIGDIR=/work

USER 10001:10001
WORKDIR /work
ENTRYPOINT ["python", "/opt/classcoder/bootstrap.py"]
CMD ["run"]
