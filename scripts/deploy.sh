#!/bin/bash
# Install the humidity plug controller on a Raspberry Pi or other Linux host.
# The service is installed but not started. Confirm the plug load first.

set -euo pipefail

INSTALL_DIR="/var/lib/humidity-plug-controller"
LOG_DIR="/var/log/humidity-plug-controller"
SERVICE_USER="humidity-plug"
SERVICE_NAME="humidity-plug-controller.service"

show_usage() {
    echo "Usage: $0 [OPTIONS]"
    echo ""
    echo "Options:"
    echo "  -i, --install-dir DIR    Installation directory (default: ${INSTALL_DIR})"
    echo "  -l, --log-dir DIR        Log directory (default: ${LOG_DIR})"
    echo "  -h, --help               Show this help message"
    echo ""
    echo "The script installs files and the systemd unit. It does not start the service."
}

while [[ $# -gt 0 ]]; do
    case $1 in
        -i|--install-dir)
            INSTALL_DIR="$2"
            shift 2
            ;;
        -l|--log-dir)
            LOG_DIR="$2"
            shift 2
            ;;
        -h|--help)
            show_usage
            exit 0
            ;;
        *)
            echo "Error: Unknown option: $1"
            echo ""
            show_usage
            exit 1
            ;;
    esac
done

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
else
    SUDO="sudo"
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "Installing humidity plug controller"
echo "Install directory: ${INSTALL_DIR}"
echo "Log directory: ${LOG_DIR}"
echo "Service user: ${SERVICE_USER}"

if ! command -v python3 >/dev/null; then
    echo "Python 3 is not installed. Python 3.11 or newer is required."
    exit 1
fi

PYTHON_VERSION="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if [ "$(printf '%s\n' "3.11" "${PYTHON_VERSION}" | sort -V | head -n1)" != "3.11" ]; then
    echo "Python 3.11 or newer is required. Found: ${PYTHON_VERSION}"
    exit 1
fi

if command -v systemctl >/dev/null && ${SUDO} systemctl is-active --quiet "${SERVICE_NAME}"; then
    echo "${SERVICE_NAME} is running. Stop it before updating the install."
    echo "The plug accepts one Modbus client at a time."
    exit 1
fi

NOLOGIN_SHELL="$(command -v nologin || true)"
if [ -z "${NOLOGIN_SHELL}" ]; then
    NOLOGIN_SHELL="/usr/sbin/nologin"
fi

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
    ${SUDO} useradd --system --home "${INSTALL_DIR}" --shell "${NOLOGIN_SHELL}" "${SERVICE_USER}"
fi

${SUDO} mkdir -p "${INSTALL_DIR}" "${LOG_DIR}" "${INSTALL_DIR}/scripts"
${SUDO} rm -rf "${INSTALL_DIR}/src"
${SUDO} cp -a "${PROJECT_ROOT}/src" "${INSTALL_DIR}/"
${SUDO} cp "${PROJECT_ROOT}/pyproject.toml" "${INSTALL_DIR}/"
if [ -f "${PROJECT_ROOT}/uv.lock" ]; then
    ${SUDO} cp "${PROJECT_ROOT}/uv.lock" "${INSTALL_DIR}/"
fi
${SUDO} cp "${PROJECT_ROOT}/env.example" "${INSTALL_DIR}/env.example"
${SUDO} cp "${PROJECT_ROOT}/README.md" "${INSTALL_DIR}/README.md"
${SUDO} cp "${PROJECT_ROOT}/scripts/test_humidity.py" "${INSTALL_DIR}/scripts/"
${SUDO} cp "${PROJECT_ROOT}/scripts/test_plug.py" "${INSTALL_DIR}/scripts/"

if [ ! -f "${INSTALL_DIR}/.env" ]; then
    ${SUDO} cp "${PROJECT_ROOT}/env.example" "${INSTALL_DIR}/.env"
    echo "Created ${INSTALL_DIR}/.env from env.example. Edit it before starting the service."
else
    echo "Keeping existing ${INSTALL_DIR}/.env"
fi

UV_BIN="$(command -v uv || true)"
SYSTEM_PYTHON="$(command -v python3)"
VENV_PYTHON="${INSTALL_DIR}/.venv/bin/python"

venv_is_usable() {
    local target
    target="$(${SUDO} readlink -f "${VENV_PYTHON}" 2>/dev/null || true)"
    [ -n "${target}" ] && ${SUDO} -u "${SERVICE_USER}" test -x "${target}"
}

if ! venv_is_usable; then
    ${SUDO} rm -rf "${INSTALL_DIR}/.venv"
fi

if [ -n "${UV_BIN}" ] && [ -f "${INSTALL_DIR}/uv.lock" ]; then
    # Pin the system interpreter. A root uv venv otherwise links to
    # /root/.local/share/uv/python, which humidity-plug cannot execute.
    ${SUDO} "${UV_BIN}" sync --frozen --no-dev --python "${SYSTEM_PYTHON}" \
        --directory "${INSTALL_DIR}"
elif [ -n "${UV_BIN}" ]; then
    if ! venv_is_usable; then
        ${SUDO} "${UV_BIN}" venv --python "${SYSTEM_PYTHON}" "${INSTALL_DIR}/.venv"
    fi
    ${SUDO} "${UV_BIN}" pip install --python "${VENV_PYTHON}" "${INSTALL_DIR}"
else
    if ! venv_is_usable; then
        ${SUDO} "${SYSTEM_PYTHON}" -m venv "${INSTALL_DIR}/.venv"
    fi
    ${SUDO} "${INSTALL_DIR}/.venv/bin/pip" install "${INSTALL_DIR}"
fi

UNIT_SOURCE="${PROJECT_ROOT}/systemd/${SERVICE_NAME}"
UNIT_TARGET="/etc/systemd/system/${SERVICE_NAME}"
${SUDO} cp "${UNIT_SOURCE}" "${UNIT_TARGET}"
if [ "${INSTALL_DIR}" != "/var/lib/humidity-plug-controller" ] || [ "${LOG_DIR}" != "/var/log/humidity-plug-controller" ]; then
    ${SUDO} sed -i \
        -e "s|/var/lib/humidity-plug-controller|${INSTALL_DIR}|g" \
        -e "s|/var/log/humidity-plug-controller|${LOG_DIR}|g" \
        "${UNIT_TARGET}"
fi

${SUDO} chown -R "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}" "${LOG_DIR}"
${SUDO} chmod 600 "${INSTALL_DIR}/.env"
${SUDO} systemctl daemon-reload

echo ""
echo "Install finished. The service was not started."
echo "1. Edit ${INSTALL_DIR}/.env"
echo "2. From ${INSTALL_DIR}, run the humidity and plug probes"
echo "3. Confirm the load attached to the plug"
echo "4. sudo systemctl enable --now ${SERVICE_NAME}"
