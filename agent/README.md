# Network Monitor Host Agent

The host agent collects authorized local CPU, memory, disk, uptime, and network-interface metrics with `psutil`, then sends them to the Network Monitor server over HTTP or HTTPS.

## Prepare the device

1. Sign in to Network Monitor.
2. Add a server or workstation device.
3. Select **Agent** as one of its monitoring methods.
4. Open the device detail page and copy its **Record ID**.

## Run from the main project folder

Test one report:

```powershell
.\.venv\Scripts\Activate.ps1
python .\agent\agent.py --once --device-id "<record-id>"
```

Run continuously:

```powershell
.\.venv\Scripts\Activate.ps1
python .\agent\agent.py --device-id "<record-id>" --interval 60
```

When the agent runs from this project, it reads the parent `.env` file and uses `http://127.0.0.1:8888` by default.

## Run on another authorized host

Install Python, `psutil`, and `python-dotenv`, then set:

```powershell
$env:NETWORK_MONITOR_URL = "https://monitor.example.com"
$env:NETWORK_MONITOR_DEVICE_ID = "<record-id>"
$env:NETWORK_MONITOR_AGENT_TOKEN = "<agent-api-token>"
python .\agent.py --once
python .\agent.py --interval 60
```

Set the same secret as `AGENT_API_TOKEN` in the server's `.env`. Use HTTPS when the agent reports across a network. Never commit or embed the token in source code.

Optional environment variables:

- `NETWORK_MONITOR_AGENT_INTERVAL`
- `NETWORK_MONITOR_AGENT_SAMPLE_INTERVAL`
- `NETWORK_MONITOR_AGENT_TIMEOUT`
- `NETWORK_MONITOR_DISK_PATH`
- `NETWORK_MONITOR_INTERFACE`
- `NETWORK_MONITOR_VERIFY_TLS`
- `NETWORK_MONITOR_CA_FILE`
