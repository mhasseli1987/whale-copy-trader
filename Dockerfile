FROM python:3.11-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc g++ libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Create logs directory
RUN mkdir -p logs data

# Set environment
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WHALE_MODE=paper \
    WHALE_LOG_LEVEL=INFO

# Expose port for Streamlit UI (if needed)
EXPOSE 8501

# Default command: run the paper agent
CMD ["python", "-m", "whale_agent.cli", "start"]