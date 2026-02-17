# Troubleshooting Guide

Common issues and solutions for Task Relay v3.2.0.

---

## Account Safety Issues

### Three-Account Isolation Model

Task Relay v3.2.0 uses a three-account model to protect your Google Home:

| Account | Role | Risk Level |
|---------|------|------------|
| **A** (main) | GCP billing + Tasks data | Medium - Tasks API only |
| **B** (protected) | Google Home owner | Protected - no Task Relay credentials |
| **C** (throwaway) | Smart Home action link | Disposable - can recreate anytime |

**Why this matters:** If Task Relay's HomeGraph integration ever gets corrupted, only Account C is affected. Your protected Account B and its devices are safe.

### Symptoms of Account Issues

If you experience any of these with Account C, stop using Task Relay and investigate:

- "1 or more providers not available" errors that persist
- Smart home devices disappear from Google Home app
- Google Home app shows sync errors for multiple integrations

### Recovery Steps (Account C Corrupted)

1. **Unlink Task Relay** from Account C's Google Home
2. **Remove Account C** from Account B's household
3. **Create new Account D** (new throwaway)
4. **Add Account D** to Account B's household
5. **Re-link Task Relay** with Account D
6. **Sync devices:** "Hey Google, sync my devices"

**No changes needed on Pi** - all Account C state is in Google's cloud.

### Fresh Start Procedure

For a complete reset:

1. Create a new throwaway Google account (Account C/D)
2. Wipe your Pi and flash fresh Raspberry Pi OS
3. Add new account to your household (Account B)
4. Follow SETUP.md from Phase 1
5. Link Task Relay integration with the new throwaway account

---

## Pi Zero W Installation Issues

### Pi Crashes During Install (Out of Memory)

The Pi Zero W has only 512MB RAM. Installing `grpcio` can cause crashes.

**Symptoms:**
- Pi becomes unresponsive during `./install.sh`
- SSH connection drops
- Pi won't respond to ping after crash

**Solution:**
The install script now automatically creates swap space. If you have an older version:

```bash
# Create swap manually before running install.sh
sudo fallocate -l 1G /swapfile
sudo chmod 600 /swapfile
sudo mkswap /swapfile
sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab

# Verify swap is active
free -h
```

Then re-run `./install.sh`.

### Install Taking Forever (30+ minutes)

This is normal if `grpcio` needs to compile from source. The install script tries to use pre-compiled binaries (piwheels) first, but if none are available for your Python version, it must compile.

**Monitor progress:**
```bash
# In another SSH session
htop           # Watch CPU/memory
free -h        # Check swap usage
```

If it's using swap heavily, it's working - just slowly.

### mDNS Not Working (can't reach task-relay.local)

**From Windows:** mDNS works in PowerShell/CMD but not WSL. Use the IP address in WSL.

**Find Pi's IP:**
```bash
# From router admin page, or on Pi directly:
hostname -I
```

---

## TTS Cast Not Working

The most common issue - speakers don't speak when commands are sent.

### Check TTS Credentials

```bash
sudo journalctl -u task-relay | grep -i "TTS"
```

If you see `google.auth.exceptions.DefaultCredentialsError`:
1. Verify `GOOGLE_APPLICATION_CREDENTIALS` is set in `.env`
2. Check the key file exists at the specified path
3. Verify Cloud Text-to-Speech API is enabled in Google Cloud Console

### Test TTS Directly

```bash
curl -X POST "http://localhost:5000/test-tts?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message": "Testing TTS cast"}'
```

If this fails, check the error message for clues.

### Chromecast Not Found

```
Chromecast 'Broadcast Speakers' not found
```

1. Verify the device name matches exactly (case-sensitive) what Google Home shows
2. Ensure Pi and Chromecast are on the same network/subnet
3. Check that mDNS/multicast traffic isn't blocked by your router
4. Try setting `CHROMECAST_IP` in `.env` for direct connection (avoids mDNS issues)

### Check Chromecast Connection

```bash
sudo journalctl -u task-relay | grep -i chromecast
```

Look for "Chromecast connected" or error messages.

### Audio Sounds Wrong or Silent

1. Test the TTS endpoint directly in a browser: `http://<pi-ip>:5000/tts/<hash>.mp3`
2. Check voice settings in `.env` — verify the voice name exists for your language code
3. Try a different voice: browse [Google Cloud TTS voices](https://cloud.google.com/text-to-speech/docs/voices)

### Try Disabling IPv6

Some users report that disabling IPv6 fixes Chromecast discovery issues.

1. Access router admin panel
2. Find IPv6 settings
3. Try disabling IPv6
4. Reboot router if you made changes

### Check Network

All devices must be on the same WiFi network.

```bash
# From Pi, check connectivity
ping -c 3 google.com

# Check Pi's IP
hostname -I
```

---

## Activation Not Working

### "I don't know how to help with that"

This means the Automation isn't set up or isn't matching.

1. Open Google Home app -> Automations
2. Verify the Automation exists with correct Starter phrase
3. Check the Actions are set correctly (SetModes + Turn On)
4. Try saying "Hey Google, sync my devices"

### Device Not Found

If Google Home says the device doesn't exist:

1. Say "task refresh" to refresh lists
2. Say "sync my devices" to update Google Home
3. Check logs for SYNC response: `sudo journalctl -u task-relay | grep SYNC`
4. Restart server: `sudo systemctl restart task-relay`

### Wrong Routine Activates

If a different routine activates than expected:

1. Check Automation Action sets the correct routine mode slug
2. Verify mode slugs in `/debug/lists` are correct
3. Check for similar-sounding Starter phrases that might conflict

---

## "No Routine Active" Error

Commands like "done" or "skip" require an active routine.

### Activate a Routine First

Use your voice command or test via API:

```bash
# First set the routine mode (get slug from /debug/lists)
curl -X POST "http://localhost:5000/smarthome?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"test","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-lists"}],"execution":[{"command":"action.devices.commands.SetModes","params":{"updateModeSettings":{"routine":"morning-routine"}}}]}]}}]}'

# Then turn on Task Lists to activate
curl -X POST "http://localhost:5000/smarthome?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"test","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-lists"}],"execution":[{"command":"action.devices.commands.OnOff","params":{"on":true}}]}]}}]}'
```

(Replace `morning-routine` with your list's slug from `/debug/lists`)

### Check Current State

```bash
curl "http://localhost:5000/debug/state?token=YOUR_TOKEN"
```

Should show the active routine. If `{"active": false}`, no routine is active.

---

## Credentials Expired

OAuth tokens can expire or be revoked.

### Symptoms

- Tasks API returns 401 errors
- TTS cast fails with auth errors

### Solution

```bash
cd ~/google-home-task-relay/pi
source venv/bin/activate
python3 setup_auth.py --tasks-only
```

This will refresh or regenerate your Tasks API credentials.

---

## Service Won't Start

### Check Service Status

```bash
sudo systemctl status task-relay
sudo journalctl -u task-relay -n 50
```

### Common Issues

**Missing credentials:**
```
FileNotFoundError: tasks_credentials.json not found
```
-> Run `python3 setup_auth.py --tasks-only`

**Port in use:**
```
Address already in use
```
-> Kill existing process:
```bash
sudo lsof -i :5000
sudo kill -9 <PID>
```

**Import errors:**
```
ModuleNotFoundError: No module named 'google'
```
-> Reinstall dependencies:
```bash
source ~/google-home-task-relay/pi/venv/bin/activate
pip install --upgrade -r ~/google-home-task-relay/pi/requirements.txt
```

### Restart Service

```bash
sudo systemctl restart task-relay
```

---

## Tasks Not Marked Complete

Background task completion should mark tasks done in Google Tasks.

### Check Tasks API Credentials

```bash
curl "http://localhost:5000/health"
```

If `tasks_api_configured: false`, credentials are missing.

### Test Tasks API

```bash
cd ~/google-home-task-relay/pi
source venv/bin/activate
python3 -c "from tasks_api import get_tasks_client; c = get_tasks_client(); print(c.get_task_lists())"
```

Should list your task lists.

### Check Logs

```bash
sudo journalctl -u task-relay | grep -i "task"
```

Look for "Task completed" or error messages.

---

## Slow Responses

Target is <200ms for Pi processing + TTS cast.

### Check Server Health

```bash
time curl http://localhost:5000/health
```

Should be <50ms locally.

### Check Request Timing

The server logs timing for each request:

```
TIMING [handle_execute] total=245.3ms | tasks_fetch=180.1ms, state_update=2.3ms, tts_cast=62.9ms
```

If `tasks_fetch` is slow:
- Check network connectivity to Google Tasks API
- Verify task cache is working (should show "Cache HIT")

If `tts_cast` is slow:
- Check Chromecast connectivity
- Verify TTS cache is working (should show "TTS cache hit")

### Check RAM Disk

```bash
df -h | grep ramdisk
```

Should show `/mnt/ramdisk` mounted. If not:
```bash
sudo mount -t tmpfs -o size=10M tmpfs /mnt/ramdisk
```

---

## Local Home SDK Issues

For faster response times via Local Home SDK.

### Check mDNS Advertisement

```bash
avahi-browse -r _task-relay._tcp
```

Should show your Pi's service.

### Check mDNS Service File

```bash
cat /etc/avahi/services/task-relay.service
```

If missing:
```bash
sudo cp ~/google-home-task-relay/pi/avahi/task-relay.service /etc/avahi/services/
sudo systemctl restart avahi-daemon
```

### Verify Pi IP in Local App

Edit `local-home-app/src/index.ts`:
```typescript
const PI_HOST = '192.168.1.xxx';  // Your Pi's actual IP
// Or use mDNS: 'task-relay.local'
```

Rebuild and redeploy.

---

## Viewing Logs

### Server Logs

```bash
# Live tail
sudo journalctl -u task-relay -f

# Last 100 lines
sudo journalctl -u task-relay -n 100

# Since last hour
sudo journalctl -u task-relay --since "1 hour ago"

# Application log file
tail -f ~/google-home-task-relay/logs/server.log
```

### Filter by Level

```bash
# Errors only
sudo journalctl -u task-relay | grep ERROR

# TTS activity
sudo journalctl -u task-relay | grep -i tts

# Timing information
sudo journalctl -u task-relay | grep TIMING

# Smart Home requests
sudo journalctl -u task-relay | grep -E "(SYNC|EXECUTE|QUERY)"
```

---

## Duplicate Announcements

### Symptoms

- Same task announced twice
- "Done" command processes twice

### Solution

The debounce system should prevent this. Check logs:

```bash
sudo journalctl -u task-relay | grep -E "(debounced|Duplicate)"
```

If you see "Duplicate event blocked" or "Command debounced", the system is working.

If duplicates still occur:
1. Check if debounce window (2 seconds) is too short
2. Look for different event IDs in logs
3. Verify requests have different timestamps

---

## Cloud Fulfillment Issues

### "1 or more providers not available" on Sync

This error means Google can't reach one of your linked integrations' cloud fulfillment URLs.

**Common cause:** Your Tailscale Funnel URL changed but the Cloudflare Worker wasn't updated.

```bash
# Test if Worker can reach Pi
curl https://your-worker.workers.dev/health

# If it returns {"service":"task-relay-cloud-fallback"} but NOT your Pi's health data,
# the Worker can't reach your Pi. Update the tunnel URL:
cd cloudflare
wrangler secret put PI_TUNNEL_URL
# Enter your Tailscale Funnel URL (e.g., https://task-relay.tail1234.ts.net)
```

### Cloudflare Worker Not Responding

```bash
# Test worker directly
curl https://your-worker.workers.dev/health
```

If failing:
1. Check Cloudflare dashboard for errors
2. Verify `wrangler deploy` completed successfully
3. Check environment variables are set

### Tailscale Funnel Not Working

```bash
# Check Funnel status
tailscale funnel status

# If not running, enable it
sudo tailscale funnel 5000

# Verify your Funnel URL
tailscale funnel status
```

If your Funnel URL changed, update the Cloudflare Worker:

```bash
cd cloudflare
wrangler secret put PI_TUNNEL_URL
# Enter your NEW Funnel URL
```

**Symptoms of wrong/outdated tunnel URL:**
- Task Relay works via Local Home SDK (direct LAN) but not via voice commands that go through the cloud
- "1 or more providers not available" when syncing devices

### Token Mismatch

If requests fail with auth errors:
1. Verify `PI_TOKEN` on Pi matches `PI_TOKEN` in Cloudflare Worker
2. Update secret: `wrangler secret put PI_TOKEN`

---

## Debug Commands

### Check All Status

```bash
# Service status
sudo systemctl status task-relay

# Health check
curl http://localhost:5000/health

# Current state
curl "http://localhost:5000/debug/state?token=YOUR_TOKEN"

# List available modes
curl "http://localhost:5000/debug/sync_payload?token=YOUR_TOKEN"

# List IDs and mode slugs
curl "http://localhost:5000/debug/lists?token=YOUR_TOKEN"
```

### Test TTS Cast

```bash
# Via API
curl -X POST "http://localhost:5000/test-tts?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"message":"Debug test message"}'
```

### Test EXECUTE

```bash
# Test task-commands device (default mode is "next" = done)
curl -X POST "http://localhost:5000/smarthome?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"test","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-commands"}],"execution":[{"command":"action.devices.commands.OnOff","params":{"on":true}}]}]}}]}'
```

---

## Lists Not Showing Up

### Refresh Lists

```bash
"Hey Google, task refresh"
-> "Refreshed N Task Lists. Sync devices to update"
```

After refresh, manually sync devices with Google:

```bash
"Hey Google, sync my devices"
```

### Check Debug Endpoint

```bash
curl "http://localhost:5000/debug/lists?token=YOUR_TOKEN"
```

If empty, check Tasks API credentials.

---

## Overlap Protection Issues

### Can't Start New Routine

If you hear "X is still active. Say stop first":

1. This is expected behavior - only one routine at a time
2. Say "Hey Google, task stop" first
3. Then start the new routine

### Routine Won't Stop

```bash
# Force clear state via stop command (set mode to stop, then turn on)
curl -X POST "http://localhost:5000/smarthome?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"stop1","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-commands"}],"execution":[{"command":"action.devices.commands.SetModes","params":{"updateModeSettings":{"command":"stop"}}}]}]}}]}'

curl -X POST "http://localhost:5000/smarthome?token=YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"requestId":"stop2","inputs":[{"intent":"action.devices.EXECUTE","payload":{"commands":[{"devices":[{"id":"task-commands"}],"execution":[{"command":"action.devices.commands.OnOff","params":{"on":true}}]}]}}]}'

# Or delete state file
rm -f /mnt/ramdisk/state.pkl
sudo systemctl restart task-relay
```

---

## Fresh Start

If all else fails, start fresh.

### Reset Credentials

```bash
rm -rf ~/.config/task-relay/*.json
cd ~/google-home-task-relay/pi
source venv/bin/activate
python3 setup_auth.py --tasks-only
```

### Reset State

```bash
rm -f /mnt/ramdisk/state.pkl
rm -f ~/.config/task-relay/state.pkl
sudo systemctl restart task-relay
```

### Reinstall

```bash
cd ~/google-home-task-relay/pi
./install.sh
```

---

## Getting Help

If issues persist:

1. Collect logs:
   ```bash
   sudo journalctl -u task-relay --since "1 hour ago" > task-relay-logs.txt
   ```

2. Note your environment:
   - Pi model
   - OS version: `cat /etc/os-release`
   - Python version: `python3 --version`
   - Speaker models

3. Check [GitHub Issues](https://github.com/sseanik/google-home-task-relay/issues)
