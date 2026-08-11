# Network Monitor

Network Monitor is a local Tornado and MongoDB web application for monitoring
servers, workstations, routers, switches, and other network devices. It supports
Ping, SNMP, and host-agent monitoring, with dashboards, alerts, settings, and
live status updates.

## Features

- Device inventory and device detail pages
- Ping latency and packet-loss monitoring
- SNMP monitoring
- Windows/Linux host metrics through the Python agent
- CPU, memory, disk, uptime, and network-interface metrics
- Alert management and configurable warning thresholds
- Live dashboard updates over WebSockets
- MongoDB persistence and metric-retention indexes
- Secure-cookie login with admin, operator, and viewer roles

## Requirements

- Windows 10 or Windows 11
- Python 3.11 or newer
- MongoDB Community Server running locally or an accessible MongoDB server
- PowerShell

## Project structure

```text
Network Monitor/
|-- agent/          Host metric collection agent
|-- database/       MongoDB connection, collections, and indexes
|-- handlers/       Tornado page, API, authentication, and WebSocket handlers
|-- monitoring/     Ping and SNMP monitoring adapters
|-- services/       Authentication, alerts, monitoring, and report services
|-- static/         Browser JavaScript and CSS
|-- templates/      Tornado HTML templates
|-- app.py          Web application entry point
|-- config.py       Environment-based application configuration
|-- .env            Local configuration and secrets (do not commit)
`-- requirements.txt
```

## Installation

Open PowerShell and go to the project folder:

```powershell
cd "C:\Users\ARUVINTEN RAMANATAHN\Dropbox\Network Monitor"
```

Create and activate a virtual environment:

```powershell
py -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

Install the required Python packages:

```powershell
python -m pip install --upgrade pip
python -m pip install -r .\requirements.txt
```

## MongoDB

Confirm that the MongoDB Windows service exists and is running:

```powershell
Get-Service MongoDB
Start-Service MongoDB
```

`Start-Service` may require an Administrator PowerShell window. If the service
does not exist, install MongoDB Community Server before starting the website.

The default database connection is:

```text
mongodb://127.0.0.1:27017
```

## Environment configuration

The application reads `.env` from the project root. A typical local file is:

```dotenv
# Application
APP_HOST=127.0.0.1
APP_PORT=8888
DEBUG=true
COOKIE_SECRET=replace-with-a-long-random-secret

# MongoDB
MONGODB_ENABLED=true
MONGODB_URI=mongodb://127.0.0.1:27017
MONGODB_DATABASE=network_monitor
MONGODB_SERVER_SELECTION_TIMEOUT_MS=5000
MONGODB_CONNECT_TIMEOUT_MS=5000
MONGODB_MAX_POOL_SIZE=50
MONGODB_MIN_POOL_SIZE=1

# Data retention
METRIC_RETENTION_DAYS=30
AUDIT_LOG_RETENTION_DAYS=90

# Host agent
AGENT_API_TOKEN=replace-with-a-different-long-random-secret
```

Generate each secret separately:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Never commit `.env` or share its secrets.

## Start the website

Make sure MongoDB is running, then execute:

```powershell
cd "C:\Users\ARUVINTEN RAMANATAHN\Dropbox\Network Monitor"
.\.venv\Scripts\Activate.ps1
python .\app.py
```

When startup succeeds, PowerShell displays:

```text
Network Monitor running at http://127.0.0.1:8888
```

Open [http://127.0.0.1:8888](http://127.0.0.1:8888) in a browser. Keep the
PowerShell window open while using the website. Press `Ctrl+C` to stop it.

### First login

When the `users` collection is empty, the first successful login creates the
administrator account. Enter the username and password that you want to keep.
Later logins must use that same account unless another user is added.

## Add a monitored device

1. Sign in to the website.
2. Open **Devices** and select **Add Device**.
3. Enter the device name, address, type, and location.
4. Select one or more monitoring methods: **Ping**, **SNMP**, or **Agent**.
5. Enable monitoring and save the device.

Ping and SNMP are scheduled by the server. Agent monitoring also requires the
host agent to run on the device being monitored.

## Run the host agent

First add a device with **Agent** selected. Open its detail page and copy its
24-character **Record ID**.

Test a single metric report:

```powershell
python .\agent\agent.py --once --device-id "PASTE_THE_REAL_RECORD_ID_HERE"
```

Start continuous reporting every 60 seconds:

```powershell
python .\agent\agent.py --device-id "PASTE_THE_REAL_RECORD_ID_HERE" --interval 60
```

Do not type `"<record-id>"` literally. It is documentation notation only. Replace
it with the actual Record ID and do not include angle brackets.

For deployment on another authorized computer, see
[`agent/README.md`](agent/README.md).

## Health check

With the website running, verify the API from another PowerShell window:

```powershell
Invoke-RestMethod http://127.0.0.1:8888/api/health
```

## Troubleshooting

### Browser says "Can't reach this page"

- Confirm that `python .\app.py` is still running.
- Read the PowerShell output for a MongoDB connection or Python error.
- Confirm MongoDB with `Get-Service MongoDB`.
- Confirm port 8888 with `Get-NetTCPConnection -LocalPort 8888`.
- Open `http://127.0.0.1:8888`, not an HTTPS address.

### Agent returns `404 Device not found`

The supplied device ID is not present in MongoDB. Add the device in the website,
enable **Agent**, copy its real Record ID, and rerun the agent command.

### Agent returns `401 Unauthorized`

The agent token does not match the server. The server's `AGENT_API_TOKEN` must
match `NETWORK_MONITOR_AGENT_TOKEN` on a remote host. Restart the server after
changing `.env`.

### PowerShell blocks virtual-environment activation

Allow scripts only for the current PowerShell process:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### Port 8888 is already in use

Either stop the existing process or change `APP_PORT` in `.env`, restart the
application, and open the new port in the browser.

## Security notes

- Monitor only systems and networks you are authorized to access.
- Use HTTPS when agents report over a network.
- Use separate random values for `COOKIE_SECRET` and `AGENT_API_TOKEN`.
- Do not expose MongoDB directly to the internet.
- Keep `.env`, logs, and database backups out of source control.
