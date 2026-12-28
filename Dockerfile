FROM ubuntu:24.04
ARG AUDIVERIS_VERSION=5.11.0
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl python3 tesseract-ocr tesseract-ocr-eng fontconfig fonts-dejavu-core && \
    curl -fsSL "https://api.github.com/repos/Audiveris/audiveris/releases/tags/${AUDIVERIS_VERSION}" -o /tmp/release.json && \
    python3 -c 'import json,sys; a=[x for x in json.load(open("/tmp/release.json"))["assets"] if x["name"].lower().endswith(".deb")]; a=[x for x in a if not any(k in x["name"].lower() for k in ("arm64","aarch64"))]; assert len(a)==1, "Expected one x86-64 Debian package"; print(a[0]["browser_download_url"])' > /tmp/package-url && \
    curl -fsSL "$(cat /tmp/package-url)" -o /tmp/audiveris.deb && \
    apt-get install -y --no-install-recommends /tmp/audiveris.deb && \
    rm -f /tmp/audiveris.deb /tmp/release.json /tmp/package-url && rm -rf /var/lib/apt/lists/*
RUN useradd -m studio
WORKDIR /app
COPY index.html score_recognition_server.py /app/
USER studio
ENV OMR_HOST=0.0.0.0 PORT=8765 AUDIVERIS_CMD=/opt/audiveris/bin/Audiveris OMR_ALLOWED_ORIGINS=https://noelpo.github.io JAVA_TOOL_OPTIONS="-Xmx1800m -XX:ActiveProcessorCount=4"
EXPOSE 8765
CMD ["python3","-u","score_recognition_server.py"]
