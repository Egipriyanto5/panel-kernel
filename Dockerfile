FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY engine.py kernel_browser.py dashboard.py ./
RUN useradd -m panel && mkdir -p /app/data && chown -R panel /app
USER panel
ENV PANEL_DATA_DIR=/app/data
EXPOSE 18084
CMD ["python3", "dashboard.py"]
