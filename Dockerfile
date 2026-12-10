FROM python:3.12-slim
WORKDIR /app
COPY night_watch ./night_watch
ENV HOST=0.0.0.0 PORT=8000
EXPOSE 8000
CMD ["python", "-m", "night_watch.server"]
