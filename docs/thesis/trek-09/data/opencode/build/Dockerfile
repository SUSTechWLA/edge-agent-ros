FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
LABEL job=trekextraura
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp/home OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=/opt/study
COPY wheels/ /opt/wheels/
RUN ["python","-B","-c","import subprocess,sys,glob;subprocess.run([sys.executable,'-m','pip','--isolated','install','--no-index','--no-cache-dir','--no-deps',*glob.glob('/opt/wheels/*.whl')],check=True)"]
COPY opencode /opt/opencode
COPY guard /opt/guard
RUN chmod 0555 /opt/opencode /opt/guard
COPY study/ /opt/study/
USER 65534:65534
WORKDIR /tmp
ENTRYPOINT ["python","-B","-u"]
