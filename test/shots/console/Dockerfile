FROM mcr.microsoft.com/playwright/python:v1.49.0-noble
RUN pip install --no-cache-dir playwright==1.49.0
WORKDIR /shots
COPY shot.py .
ENTRYPOINT ["python", "-u", "shot.py"]
