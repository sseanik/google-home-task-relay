# Voice Commands Reference

All Task Relay v3.2.0 voice commands for Google Home.

---

## How Voice Commands Work

Task Relay uses **Google Home Automations** to map voice phrases to device commands using the Modes trait.

```
"Ok Google, start morning routine"
         |
         v
+---------------------------------------------+
|          GOOGLE HOME AUTOMATION              |
|  Starter: "start morning routine"            |
|  Actions:                                    |
|    1. Set Task Lists routine to "morning"   |
|    2. Turn on Task Lists                    |
+---------------------------------------------+
         |
         v
+---------------------------------------------+
|         TASK RELAY DEVICE                    |
|  SetModes: routine = "morning-routine"       |
|  OnOff: on = true                           |
|  -> Activates Morning Routine               |
+---------------------------------------------+
```

**Activation commands** require Automations (one-time setup per routine).
**Control commands** can use Automations or work with the default mode.

---

## Command Categories

| Category | Purpose | Automation Required? |
|----------|---------|---------------------|
| Activation | Start a routine | Yes |
| Control | Navigate tasks | No (for default) / Yes (for skip, repeat, stop) |
| Maintenance | Refresh cache | Yes |

---

## Activation Commands

Start a task list routine via Google Home Automations (required for each routine).

### Setting Up Activation Commands

For each routine, create an Automation:

1. Open Google Home app
2. Automations -> Add
3. **Starter**: Your voice phrase (e.g., "start morning routine")
4. **Actions** (add both):
   - Set Task Lists routine to "morning-routine" (or your list's slug)
   - Turn on Task Lists
5. Save

**Example Automation for "start morning routine":**
```
Starter: "start morning routine"
Actions:
  1. Set Task Lists routine → morning-routine
  2. Turn on Task Lists
```

**Response:** "Morning Routine. First task is {first task}"

### Finding Your List's Slug

The slug is your list name converted to lowercase with hyphens:
- "Morning Routine" → "morning-routine"
- "Night Routine" → "night-routine"
- "Gym Workout" → "gym-workout"

You can also check `/debug/lists` endpoint to see all slugs.

### If Another Routine is Active

```
"Ok Google, start night routine"
-> "Morning Routine is still active. Say stop first."
```

---

## Control Commands

Control the active routine using the Task Commands device.

### Quick Commands (Default Mode)

By default, Task Commands is set to "next" mode:

| Say | Effect |
|-----|--------|
| "Hey Google, turn on Task Commands" | Mark complete, announce next (default) |

### Using Different Commands

To use skip, repeat, or stop, create Automations:

**"task skip" Automation:**
```
Starter: "task skip"
Actions:
  1. Set Task Commands command → skip
  2. Turn on Task Commands
```

**"task repeat" Automation:**
```
Starter: "task repeat"
Actions:
  1. Set Task Commands command → repeat
  2. Turn on Task Commands
```

**"task stop" Automation:**
```
Starter: "task stop"
Actions:
  1. Set Task Commands command → stop
  2. Turn on Task Commands
```

| Say | Effect |
|-----|--------|
| "Hey Google, task skip" | Skip current (moves to end) |
| "Hey Google, task repeat" | Say current task again |
| "Hey Google, task stop" | End the routine |

### Task Done

**Response (has next task):** "Next is {next task}"
**Response (last task):** "{Routine name} completed"

Tasks are automatically marked complete in Google Tasks.

### Task Skip

**Response:** "Skipped. Next is {next task}"

The skipped task moves to the end of the list so you can come back to it.

### Task Repeat

**Response:** "The task is {current task}"

Useful if you didn't hear the task clearly.

### Task Stop

**Response:** "{Routine name} stopped. {X} of {Y} tasks remaining"

Clears the active routine state completely.

### If No Routine Active

```
"Hey Google, turn on Task Commands"
-> "No routine active"
```

---

## Maintenance Commands

Keep the system cache up to date and check progress.

| Say | Effect |
|-----|--------|
| "Hey Google, sync my devices" | Tell Google about new/changed lists |

### Refresh Command

To refresh task lists, create an Automation:

**"task refresh" Automation:**
```
Starter: "task refresh"
Actions:
  1. Set Task Commands command → refresh
  2. Turn on Task Commands
```

Then say: "Hey Google, task refresh"

### Refresh

**Response (changes detected):** "Refreshed {N} Task Lists. Sync devices to update"
**Response (no changes):** "Refreshed {N} Task Lists"

Refresh detects changes (added/removed/renamed lists and tasks) and re-synthesizes TTS audio for any changed task titles.

**Important:** After refresh, if changes were detected, manually say "Hey Google, sync my devices" to update Google Home. This two-step process gives you control over when the Home Graph is updated.

Use this:
- After creating a new list in Google Tasks
- If a list seems missing
- Before setting up Automations for a new list
- To get latest tasks if you edited them in Google Tasks app
- After renaming tasks (TTS audio will be regenerated)

---

## Complete Device Reference

### Device 1: Task Commands

| Device ID | Purpose |
|-----------|---------|
| `task-commands` | Control actions with Modes trait |

**Available Modes (command):**
| Mode | Effect |
|------|--------|
| `next` | Complete current task, announce next (default) |
| `skip` | Skip current task (moves to end) |
| `repeat` | Repeat current task announcement |
| `stop` | Stop active routine |
| `refresh` | Refresh lists and active tasks |

### Device 2: Task Lists

| Device ID | Purpose |
|-----------|---------|
| `task-lists` | Routine selection with Modes trait |

**Available Modes (routine):**
Dynamically generated from your Google Tasks lists. Each list becomes a mode with a slugified name.

Example:
- "Morning Routine" → mode `morning-routine`
- "Evening Routine" → mode `evening-routine`

---

## Workflow Examples

### Morning Routine (Daily)

```
You: "Ok Google, start morning routine"
Home: "Morning Routine. First task is Make the Bed"

[Make bed]

You: "Hey Google, turn on Task Commands"
Home: "Next is Brush Teeth"

[Brush teeth]

You: "Hey Google, turn on Task Commands"
Home: "Next is Feed Cat"

[Already fed cat earlier]

You: "Hey Google, task skip"
Home: "Skipped. Next is Get Dressed"

[Get dressed]

You: "Hey Google, turn on Task Commands"
Home: "Next is Feed Cat"

[Now feed cat]

You: "Hey Google, turn on Task Commands"
Home: "Morning Routine completed"
```

### Adding a New Routine (One Time)

```
[Create "Gym Routine" list in Google Tasks app]

You: "Hey Google, task refresh"
Home: "Refreshed 6 Task Lists. Sync devices to update"

You: "Hey Google, sync my devices"
Home: [Devices synced]

[Create Automation in Google Home app:
 Starter: "start gym routine"
 Actions: Set Task Lists routine → gym-routine
          Turn on Task Lists]

You: "Ok Google, start gym routine"
Home: "Gym Routine. First task is Warm up stretches"
```

---

## Tips

### Didn't Hear the Task?
Say "Hey Google, task repeat" to hear it again.

### Need to Pause?
Just walk away. State is preserved. Say "task repeat" when you return.

### Want to Restart?
Say "task stop" then start again. All tasks will be incomplete.

### Custom Activation Phrases
You can use any phrase you want as the Automation starter:
- "time to wake up" instead of "start morning routine"
- "bedtime" instead of "start night routine"
- "let's work out" instead of "start gym routine"

The Actions stay the same (Set Task Lists routine + Turn on Task Lists).

---

## Troubleshooting

### "I don't know how to help with that"
- Check Automation exists in Google Home app
- Verify starter phrase matches what you said
- Say "Hey Google, sync my devices" to refresh

### No Response After Activation
- Check Pi server is running
- Check logs: `sudo journalctl -u task-relay -f`
- Verify Chromecast speaker group is configured

### "Something went wrong"
- Check internet connectivity
- Check Pi is reachable

### Lists Not Showing Up
- Say "Hey Google, task refresh" (refreshes from Google Tasks)
- Then say "Hey Google, sync my devices" (updates Google Home)
- Check the `/debug/lists` endpoint to see cached lists

See [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for more help.
