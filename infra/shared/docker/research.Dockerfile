FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RESEARCH_PROVIDER=gemini
LABEL org.quantnest.research-contract="open-research-v2"
WORKDIR /opt/quantnest
COPY research_service/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.lock
COPY research_service/ /opt/quantnest/research_service/
RUN useradd --system --uid 10001 quantnest
USER quantnest
HEALTHCHECK --interval=20s --timeout=5s --start-period=20s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=3).close()"
CMD ["uvicorn","research_service.main:app","--host","0.0.0.0","--port","8001","--workers","1","--timeout-graceful-shutdown","15","--no-access-log"]
