# Task Relay - Simple Guide

A plain English explanation of how Task Relay works, what you need to know, and how to use it.

---

## What Is This?

Task Relay lets you use your voice to work through task lists from Google Tasks. You say "start morning routine" and your Google Home speakers announce each task. When you're done with a task, you say "turn on Task Commands" and it announces the next one.

**Example:**
```
You: "Ok Google, start morning routine"
Speaker: "Morning Routine. First task is Make the Bed"

[You make the bed]

You: "Hey Google, turn on Task Commands"
Speaker: "Next is Brush Teeth"

[You brush your teeth]

You: "Hey Google, turn on Task Commands"
Speaker: "Morning Routine completed"
```

---

## The Pieces Involved

Here's everything that's connected and what each piece does:

### 1. Google Tasks (Your Phone)
This is where your actual task lists live. You create lists like "Morning Routine" with tasks like "Make the Bed", "Brush Teeth", etc. This is the **Google Tasks app** on your phone.

### 2. Google Home / Nest Speakers
These are the speakers that listen to your voice and speak the responses. You need at least one, but two or more is better.

### 3. Raspberry Pi (The Brain)
A small computer that runs 24/7 in your house. It's the "brain" that:
- Knows which routine is active
- Tracks which task you're on
- Synthesizes speech and casts it to your speakers

### 4. Google Cloud (The Middleman)
When you speak to Google Home, your voice goes to Google's servers in the cloud. Google then sends commands to your Pi.

### 5. Google Home App (For Setup)
The app on your phone where you:
- Create "Automations" (voice trigger -> action)
- Manage your speakers
- Link Task Relay as a smart device

---

## How Commands Flow

When you say "start morning routine":

```
Your Voice
    |
Google Home speaker (hears you)
    |
Google Cloud (understands the words)
    |
Google Home Automation (matches "start morning routine" to an action)
    |
Raspberry Pi (looks up the routine, gets tasks)
    |
TTS Cast: Pi synthesizes audio and casts to Chromecast speaker group
    |
Speaker plays the announcement
```

It sounds complex, but it all happens in about 1-2 seconds.

---

## Voice Commands Reference

### Starting a Routine

Requires a Google Home Automation for each routine (see setup below).

| What You Say | What Happens |
|--------------|--------------|
| "Ok Google, start morning routine" | Starts that routine |
| "Ok Google, start [routine name]" | Starts that routine |

### Control Commands

| What You Say | What Happens |
|--------------|--------------|
| "Hey Google, turn on Task Commands" | Marks current task complete, announces next task (default mode) |
| "Hey Google, task skip" | Skips current task (moves it to end of list) |
| "Hey Google, task repeat" | Says the current task name again |
| "Hey Google, task stop" | Stops and clears the active routine |

### Maintenance Commands

| What You Say | What Happens |
|--------------|--------------|
| "Hey Google, task refresh" | Refreshes all lists, detects changes |
| "Hey Google, sync my devices" | Tells Google about any new/changed lists |

**Note:** Skip, repeat, stop, and refresh commands require Automations (one-time setup). See "Initial Setup" section.

---

## Initial Setup (One Time)

### What's Already Done (Assuming Pi is Set Up)
1. Pi is running with the server software
2. Task Relay is linked in Google Home app

### What You Do

**Step 1: Sync devices with Google**
```
"Hey Google, sync my devices"
```

**Step 2: Create Control Automations**

Create these Automations in Google Home app for control commands:

| Starter Phrase | Action 1 | Action 2 |
|----------------|----------|----------|
| "task skip" | Set Task Commands command → skip | Turn on Task Commands |
| "task repeat" | Set Task Commands command → repeat | Turn on Task Commands |
| "task stop" | Set Task Commands command → stop | Turn on Task Commands |
| "task refresh" | Set Task Commands command → refresh | Turn on Task Commands |

**Step 3: Create a Routine Automation**

For each routine in Google Tasks:
1. Open Google Home app
2. Go to Automations -> Add
3. Set Starter: "start morning routine"
4. Add Actions:
   - Set Task Lists routine → morning-routine
   - Turn on Task Lists
5. Save

**Step 4: Test it**
```
"Ok Google, start morning routine"
-> "Morning Routine. First task is Make the Bed"

"Hey Google, turn on Task Commands"
-> "Next is Brush Teeth"
```

---

## Adding More Routines Later

Let's say you want to add a "Gym Routine":

**Step 1: Create the list in Google Tasks**
On your phone, open Google Tasks and create a new list called "Gym Routine". Add tasks to it.

**Step 2: Refresh the lists**
```
"Hey Google, task refresh"
-> "Refreshed 6 Task Lists. Sync devices to update"
```

**Step 3: Sync devices**
```
"Hey Google, sync my devices"
```

**Step 4: Create Automation**
In Google Home app:
- Starter: "start gym routine"
- Actions:
  - Set Task Lists routine → gym-routine
  - Turn on Task Lists

---

## What Happens When...

### ...the routine is done?
When you say "done" on the last task:
- Speaker says "{Routine name} completed"
- The routine is cleared
- You need to start it again to use it

### ...the Pi restarts?
- Any active routine is cleared
- You need to start the routine again
- This is intentional - prevents confusion from stale routines

### ...you start a routine while one is active?
```
"Ok Google, start night routine"
-> "Morning Routine is still active. Say stop first."
```
You must stop the current routine before starting another.

### ...you say "done" with no routine active?
```
"Hey Google, turn on Task Commands"
-> "No routine active"
```

### ...the internet goes down?
Commands won't work (they go through Google's cloud). The Pi keeps running, so as soon as internet returns, you can continue.

### ...a speaker doesn't respond?
The system casts audio directly to the Chromecast speaker group configured in your settings. Check that:
- The speaker group exists in Google Home
- The `CHROMECAST_DEVICE` setting matches the group name exactly
- The speakers are on the same network as the Pi

---

## Understanding Caching (Why It's Fast)

### The Problem
Google Tasks API can be slow (500ms+). If we fetched fresh data every time, responses would feel sluggish.

### The Solution: Caching
The Pi keeps a local copy of your tasks. When you say "done":
1. Pi uses the cached tasks (instant)
2. Announces the next task (you hear this immediately)
3. THEN updates Google Tasks in the background
4. THEN refreshes the cache for next time

### When Cache Refreshes
- **Automatic**: Daily at midnight (background)
- **On demand**: "Hey Google, task refresh" (requires Automation setup)

### Cache Freshness
If you say "done" twice within 5 seconds, the second one uses cache without re-fetching. This prevents hammering Google's servers.

---

## Performance: Where Time Goes

When you say "done", here's roughly what happens:

| Step | Time |
|------|------|
| Google hears and processes your voice | ~500ms |
| Google sends command to Pi | ~100ms |
| Pi processes and casts TTS | ~100ms |
| Speaker receives and speaks | ~300ms |
| **Total** | **~1-1.5 seconds** |

The Pi's portion is optimized to be <100ms. The rest is Google's infrastructure.

---

## The Speaker Group

### Why a Speaker Group?
The Pi casts audio to a specific Chromecast speaker group. This ensures only the speakers you want hear the announcements.

### How to Set It Up
1. Open Google Home app
2. Create a speaker group (e.g., "Broadcast Speakers")
3. Add the speakers you want to hear announcements
4. Set `CHROMECAST_DEVICE` in your `.env` to match the group name exactly

### Example Setup
- Kitchen Display -> in speaker group
- Bedroom Speaker -> in speaker group
- Bathroom Speaker -> NOT in the group (don't want announcements there)

---

## Troubleshooting Quick Reference

| Problem | Solution |
|---------|----------|
| "I don't understand" | Check your Automation exists in Google Home app |
| No response at all | Check Pi is running: `sudo systemctl status task-relay` |
| "Something went wrong" | Check internet connection |
| Wrong routine starts | Check Automation points to correct routine mode |
| Speakers don't speak | Verify speaker group name matches `CHROMECAST_DEVICE` |
| New list not appearing | Say "task refresh" then "sync my devices" |

---

## Glossary

| Term | Meaning |
|------|---------|
| **Mode** | A selectable option within a device (e.g., "morning-routine" mode on Task Lists) |
| **Automation** | A Google Home rule: "when I say X, do Y" |
| **TTS Cast** | Text-to-Speech audio sent directly to Chromecast speakers |
| **Cache** | A local copy of data for faster access |
| **Slug** | A URL-friendly version of a name ("Morning Routine" → "morning-routine") |

---

## Quick Reference Card

### Daily Use
```
"Ok Google, start [routine name]"       - Begin a routine
"Hey Google, turn on Task Commands"     - Complete current task (default mode)
"Hey Google, task skip"                 - Skip current task
"Hey Google, task repeat"               - Hear current task again
"Hey Google, task stop"                 - End the routine
```

### Maintenance
```
"Hey Google, task refresh"              - Refresh lists from Google Tasks
"Hey Google, sync my devices"           - Tell Google about list changes
```

**Tip:** Always say "sync my devices" after refresh when changes are detected.

---

## FAQ

**Q: Can I have multiple routines running at once?**
A: No, only one routine can be active at a time.

**Q: What if I forget what task I'm on?**
A: Say "Hey Google, task repeat" to hear the current task.

**Q: Do tasks get marked complete in Google Tasks?**
A: Yes, automatically when you complete them.

**Q: What if I want to skip a task permanently?**
A: Delete it in Google Tasks app, then say "task refresh".

**Q: Can I use this on my phone instead of speakers?**
A: The announcements go to speakers. You interact via voice or the Google Tasks app on your phone.

**Q: What happens if I rename a task list?**
A: Say "task refresh" then "sync my devices" — it detects the change and updates Google Home. You'll also need to update the Automation for that routine to use the new slug.

**Q: How do I see what lists are available?**
A: The debug endpoint shows this: `http://task-relay.local:5000/debug/lists?token=YOUR_TOKEN`
