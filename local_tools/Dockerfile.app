# Build explicitly; no runtime package installation or network downloads.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
RUN mkdir /data /bundle && chown 65534:65534 /data /bundle
COPY _app_worker.py /usr/local/lib/nlp_c_app_worker.py
RUN chmod 0444 /usr/local/lib/nlp_c_app_worker.py
USER 65534:65534
WORKDIR /tmp
ENTRYPOINT ["python", "-I", "-B", "-u", "/usr/local/lib/nlp_c_app_worker.py"]
