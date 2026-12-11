FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLBACKEND=Agg
RUN pip install --no-cache-dir numpy==2.3.5 pandas==2.3.3 matplotlib==3.10.8
COPY container_entry.py /opt/crew/container_entry.py
USER 65532:65532
WORKDIR /work
ENTRYPOINT ["python", "-I", "/opt/crew/container_entry.py"]
