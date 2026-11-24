# A Linux desktop for testing dictation without a screen: X11 (Xvfb + Openbox) and Wayland
# (Sway, headless). Build and run from the repo root:
#   docker build -f tests/linux/Dockerfile -t whispercpp-extras-linux-test .
#   docker run --rm whispercpp-extras-linux-test                                  # desktop tests
#   docker run --rm whispercpp-extras-linux-test /venv/bin/python -m pytest tests   # unit tests
FROM debian:trixie-slim
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 \
        gir1.2-ayatanaappindicator3-0.1 \
        libportaudio2 fonts-inter fonts-dejavu-core fontconfig \
        xvfb x11-xserver-utils openbox xdotool xclip \
        sway wtype grim wl-clipboard curl dbus-daemon dbus-bin \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home tester
COPY dictate/requirements.txt /tmp/requirements.txt
COPY tests/requirements.txt /tmp/test-requirements.txt
RUN python3 -m venv --system-site-packages /venv \
    && /venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt -r /tmp/test-requirements.txt
COPY dictate /src/dictate
COPY cli /src/cli
COPY tests /src/tests
USER tester
WORKDIR /src
# a D-Bus session, as every desktop has one (the tray icon needs it)
CMD ["dbus-run-session", "--", "bash", "tests/linux/run.sh"]
