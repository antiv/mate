# The sandbox agents' code runs in: documents/design/code-sandbox.md.
# How to run it, with no network and few rights, is in docker-compose.yml.
FROM python:3.12-slim

COPY requirements.lock /requirements.lock
RUN pip install --no-cache-dir --require-hashes --only-binary :all: -r /requirements.lock

# The sockets MATE connects to. The code's user can't enter the folder they are in.
RUN mkdir -p /run/sandbox/sockets && chmod 700 /run/sandbox

COPY runner.py /runner.py

# -I: nothing from the environment or the working directory is imported
CMD ["python", "-I", "/runner.py"]
