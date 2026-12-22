FROM python:3.12-slim
WORKDIR /app
COPY recovery.py actions.json ./
ENV PYTHONUNBUFFERED=1
EXPOSE 5001
CMD ["python3", "recovery.py"]
