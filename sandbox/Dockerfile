FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg
COPY requirements.txt /opt/crew/requirements.txt
RUN pip install --no-cache-dir -r /opt/crew/requirements.txt && pip check
COPY container_entry.py /opt/crew/container_entry.py
USER 65532:65532
WORKDIR /work
ENTRYPOINT ["python", "-I", "/opt/crew/container_entry.py"]
