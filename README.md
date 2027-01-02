<p align="center">
  <img src="docs/logo.svg" alt="MowBite logo" width="96">
</p>

<h1 align="center">MowBite for Home Assistant</h1>

<p align="center">
  A Home Assistant integration for robot mowers that run OpenMower or MowBite OS.<br>
  With the map and the look of MowBite. It talks to the mower's MQTT broker directly, no cloud and no add-on.
</p>

<p align="center">
  <a href="https://github.com/mkaaaaaay/mowbite-ha/releases"><img src="https://img.shields.io/github/v/release/mkaaaaaay/mowbite-ha?label=release&color=d4ac4a" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.9%2B-5b9df0" alt="Home Assistant 2026.9 or newer">
  <img src="https://img.shields.io/badge/HACS-default-5b9df0" alt="In the HACS default list">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-4cbf72" alt="License: AGPL-3.0"></a>
  <a href="https://discord.gg/VpPFRx9Ce4"><img src="https://img.shields.io/badge/Discord-MowBite-5865f2?logo=discord&logoColor=white" alt="MowBite Discord"></a>
</p>

<p align="center">
  <a href="#get-started"><b>Get started</b></a> ·
  <a href="#the-card"><b>The card</b></a> ·
  <a href="#notifications"><b>Notifications</b></a> ·
  <a href="#troubleshooting"><b>Troubleshooting</b></a> ·
  <a href="https://mowbite.com/home-assistant/"><b>Website</b></a> ·
  <a href="https://discord.gg/VpPFRx9Ce4"><b>Discord</b></a>
</p>

![The MowBite card in Home Assistant: the status, the buttons and the map in the garden style](docs/card.webp)

<p align="center">
  <a href="https://youtu.be/nUGaw1tlYOk"><img src="docs/video.webp" width="640" alt="MowBite in 83 seconds (YouTube)"></a><br>
  <sub>MowBite in 83 seconds, on YouTube</sub>
</p>

MowBite for Home Assistant brings a robot mower that runs [OpenMower](https://github.com/ClemensElflein/OpenMower)
or [MowBite OS](https://github.com/mkaaaaaay/mowbite-os) into Home Assistant: the mower with start, pause and go
home, its sensors, a GPS tracker, events for automations and push notifications. It reads what the mower publishes on
its own MQTT broker.

The MowBite card shows the mower the way the dashboard of the [MowBite app](https://github.com/mkaaaaaay/mowbite)
does: the status, the buttons and the live map. The app is not needed. With its address set, the card takes your
colours, icons and garden pictures from it, and more entities come (schedule, statistics, maintenance).

> [!NOTE]
> The integration only shows what your mower has. Entities that need a newer OpenMower, MowBite OS, the MowBite app
> or the MowBite Planner come once the mower first provides the data. See [Which mower](#which-mower).

MowBite for Home Assistant is a community project and not affiliated with Airseekers, YardForce or Home
Assistant. Questions, test reports and news: the [MowBite Discord](https://discord.gg/VpPFRx9Ce4). The integration
and the card are also shown on [mowbite.com](https://mowbite.com/home-assistant/).

## Contents

- [What it does](#what-it-does)
- [Get started](#get-started)
- [Which mower](#which-mower)
- [Entities](#entities)
- [The card](#the-card)
- [Notifications](#notifications)
- [How it works](#how-it-works)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [The MowBite project](#the-mowbite-project)
- [License](#license)

## What it does

| | |
| --- | --- |
| **Mower** | A lawn mower entity with start, pause and go home, so Home Assistant's own mower controls work with it. Start goes on where a paused mow stopped. |
| **Sensors** | Battery, state, GPS quality and accuracy, voltages and temperatures. Emergency stop, charging, rain and GPS fix as binary sensors. |
| **Position** | A GPS tracker from the mower's map position, for zones in automations and the Home Assistant map. |
| **Progress** | The area being mowed, how far through it is, the last problem the mower had and the lawn's area. |
| **Buttons** | Skip an area, and reset an emergency stop. The reset is off by default, and the card asks before it sends it. |
| **Events** | All areas done, heading home with the reason, docking failed, GPS lost, emergency stop and more. Each comes with a message in Home Assistant's language. |
| **Notifications** | A blueprint for push messages: pick your phone and the events. Every message has buttons to snooze. |
| **Cameras** | On a mower that runs MowBite OS with cameras: the live picture of each one through Home Assistant, and the photo of the obstacle seen last. |
| **The MowBite card** | The status, the buttons and the map with the areas, obstacles, the docking station, the mower and its track. It comes with the integration, no resource to add. |
| **Map like in MowBite** | With the address of your MowBite app set, the map uses its colours, icons and garden style. A card can have the garden style without it too. |
| **Schedule and maintenance** | With the MowBite address set: the schedule's switches, a mowing calendar, blade time, runs and maintenance reminders. Off at first. |

## Get started

![Install, add the mower, add the card, get told](docs/get-started.svg)

You need Home Assistant 2026.9 or newer and the MQTT broker on your mower reachable from Home Assistant (port 1883,
with MowBite OS also port 8443 for the encrypted connection).

1. **Install.** The integration is in the default list of HACS. Search for MowBite in HACS, download it and restart
   Home Assistant, or open it in your HACS directly:

   [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=mkaaaaaay&repository=mowbite-ha&category=integration)

   By hand: copy `custom_components/mowbite` into the `custom_components` folder of your Home Assistant
   configuration and restart.
2. **Add the mower.** Settings, Devices & services, Add integration, MowBite. It checks that a mower
   answers before it saves. Several mowers work too, each is its own entry.
   - **Broker host**: usually the mower itself, `openmower` or its IP address. **Port** 1883.
   - **Topic prefix**: empty on the mower's own broker. Only if your mower publishes behind a prefix, for example
     `openmower/` when it's bridged to another broker.
   - **Username and password**: only if your broker has a login. On MowBite OS with its login switched on, the
     access you create for Home Assistant in the MowBite app. The app's list of accesses shows when Home Assistant
     last connected with it.
3. **Add the card.** Edit a dashboard, add a card and search for MowBite. See [The card](#the-card).
4. **Get told.** Make an automation from the blueprint that comes with the integration. See
   [Notifications](#notifications).

More settings are under **Configure** on the integration:

| | |
| --- | --- |
| **MowBite address** | Where your MowBite container runs, for example `http://openmower:8082`. Optional. Without it the map is always shown, plain, with MowBite's default colours and icons. A card can still have the garden style (`map_style: garden`). |
| **Show the map** | When the cards show the map: as set in the MowBite app (always without a MowBite address), only while the mower drives, always or never. A card can still have its own setting. |
| **Mower sizes** | For the mower's outline and the strip its blade cuts on the map. Pick your mower, or Own sizes for a form like the one in the MowBite app (in cm, from the middle between the rear drive wheels). Sizes set in the MowBite app come first, then the ones the MowBite Planner has, then these. |

## Which mower

A mower that runs OpenMower:

| OpenMower | What comes with it |
| --- | --- |
| **1.0.2 and newer** | The mower, its sensors and the map. |
| **1.1.1** | The GPS tracker. It needs the GPS datum OpenMower publishes from then on. |
| **1.3.0** | The mower moving on the map and its track, the events, the runs of the day and the track of a job that was already running when Home Assistant started. |
| **1.4.0** | The event for a mow motor that didn't start. |
| **Current edge** (not in a release yet) | Dropping an interrupted job, how far through the area and the lanes left without the MowBite Planner, and the reason for an emergency stop without the MowBite address. |

A mower that runs [MowBite OS](https://github.com/mkaaaaaay/mowbite-os), new in 0.7.0:

| | |
| --- | --- |
| **The same entities** | MowBite OS speaks OpenMower's MQTT and rpc interface, so the mower, its sensors, the map, the track and the events are there as with OpenMower. |
| **Schedule and maintenance** | They are the mower's own there. The integration reads and changes them over the mower's rpc, the MowBite address is not needed for them. |
| **Why it stopped** | An emergency stop names its reasons (stop button, lifted, bumper and more). Events tell why mowing did not start, why it paused and that the position jumped, in the words the MowBite app uses. |
| **Driving while idle** | A drive to a place, a calibration or a setup step is neither docked nor idle. The mower's state is unknown then, the state sensor and the card say what it drives for. |
| **Planning** | While a job stands and waits for the plan of its area, the state sensor and the card say so (MowBite OS api 116). The mower itself still shows as mowing, it goes on by itself. |
| **Skipped areas** | An area the planner can't plan is told as skipped, with why. |
| **Cameras** | New in 0.8.0: a camera entity for each camera of the mower, with its live picture in Home Assistant's camera view and picture cards. A camera that gives MJPEG comes through Home Assistant, also away from home, the mower itself is not reached from outside. Everyone watching in Home Assistant shares one stream from the mower, which gives at most two at once, the MowBite app counts too. A still on a dashboard is the newest picture while someone watches, otherwise one is taken at most every 10 s. New in 0.8.2: a camera that only gives WebRTC, like the Tron's stereo camera, plays it in Home Assistant's camera view, as smooth as in the app. Its picture goes from the mower straight to the browser, so it only shows where the browser reaches the mower (at home or through a VPN), each viewer takes one of the mower's places, and it has no still. Home Assistant only connects to the address the mower gives when it's the mower's own IPv4 in its network, and follows no redirect. |
| **Last obstacle** | New in 0.8.0, on mowers with an obstacle sensor: the photo of the obstacle seen last, with what it was and what the mower did. Off at first, it can show people in the garden. |
| **Obstacle detection** | New in 0.7.1, on mowers with an obstacle sensor: a sensor says whether the detection sees, and why not (too dark, lens covered, no picture and more, from MowBite OS api 101 also no status while it doesn't run). An event tells when that changes, another one when mowing starts while it can't see, and one when it gets no status during a job and again once it does. The mower mows on then, the event is only a notice. |
| **Theft alarm** | New in 0.8.7, from MowBite OS api 95: a binary sensor turns on when the mower is lifted, moved, or carried off from its dock, with why, since when, and how far. It is only monitored while in the dock, not while on the lawn. An event reports this, and another fires when it's cleared. It is cleared in the MowBite app. Its position stays in the app. Home Assistant asks for it each time the mower comes back, and keeps it on while the mower is gone (after a restart of Home Assistant it's unknown until the mower is back). |
| **Emergency stop** | New in 0.8.12, where supported by MowBite OS: the "Stop (emergency stop)" button stops the mower and its blade like STOP on the mower. It also works when Home Assistant can't log in, for example until the new login is set up. The mower then stays stopped until the emergency stop is reset, either in the MowBite app or with the reset button in Home Assistant (disabled by default). A mower that is already idle isn't locked and can still start later on its schedule. Home Assistant shows a notification in that case. If the mower doesn't confirm the stop within 8 seconds, Home Assistant shows an error, though the stop command may still reach it later. It needs a network connection and doesn't replace STOP on the mower. |
| **Encrypted connection** | New in 0.8.13, where supported by MowBite OS: Home Assistant switches to the mower's encrypted connection (port 8443) by itself while the mower is idle. It then replaces its password at the mower with a new one, since the old one was sent unencrypted before. You don't have to enter anything. From then on it only logs in over the encrypted connection, and only to your mower. This covers control, status and cameras, but not the MowBite address set under Configure. The emergency stop button also works without encryption. Create a separate access in the app for each program: any other program using the same access is locked out by the new password, and so is a Home Assistant restored from an older backup. |
| **Interface level** | If MowBite OS speaks another level of its interface than this integration, the mower is only paused or sent home from here until both fit. A repair says which one to update. |

> [!WARNING]
> MowBite OS is a beta, and its support here is new and has seen few mowers so far. Read [Safety](https://github.com/mkaaaaaay/mowbite-os#safety) of MowBite OS.

## Entities

The sensors of the first list are always there. One your OpenMower doesn't report stays unavailable, the charge
current with `ignore_charging_current` for example. One it stops reporting is unavailable after half a minute. The
other entities come once the mower or the app first provides the data, and stay after that, also while the mower is
off for the winter. None of them shows that your mower can't do.

<details>
<summary><b>Always there</b></summary>

- **The mower**: start, pause and go home. Start, continue and mowing the leftovers are refused while an emergency
  stop is on, also from an automation, and checked again once the planner got the leftovers ready. Leftovers got
  ready without a start are taken back, so the next start mows everything (a planner that tells its interface, 6
  or later; with an older one they end after 15 minutes). They and the
  emergency reset go out only with a state of the mower from the last 5 seconds, and on MowBite OS only once it told
  the level of its interface since connecting or starting. If starting the mower or resetting its
  emergency stop isn't confirmed within 5 seconds, the action fails, and Home Assistant drops the connection to keep
  the command from arriving much later. If this happens when mowing only the leftovers, starting again within
  15 minutes may also mow only the leftovers.
- **Pause and go home** always go out while connected, as what stops the mower in the state it's in. Without a
  connection, Home Assistant tries to connect right away and sends them once it's connected. If that doesn't work
  within about 12 seconds, the action fails. While it leaves
  the dock both stop it where it is, it doesn't drive back in by itself; so does a pause on its way home, and both
  while MowBite OS drives for something else (finding its heading, a calibration, a setup step). The action is done
  once the mower shows that it stopped or heads home, after 2 to 3 seconds. If it doesn't within 15 seconds, the action
  fails, so an automation can tell you, and should it then start to mow within 90 seconds, the stop goes out again.
  Along a perimeter wire OpenMower can't be stopped: leaving the dock it's stopped once it mows, on its way home it
  drives on into the dock.
  Stopped at an obstacle, MowBite OS automatically resumes mowing with the blade running once the path stays clear
  or it finds a way around. The card says so and keeps the pause button, a pause then holds the mower until someone
  continues.
  In OpenMower's automatic mode, and in the semi-automatic one with a job begun, the mower would set off again by
  itself once it's ready. From OpenMower 1.5.0 on, a stop while it leaves the dock and a pause on its way home therefore
  also set OpenMower's own pause (`manual_pause_mowing`), the next start takes it off again. If it can't be set, the
  action fails. An OpenMower before 1.5.0 does set off again after them.
- **Sensors**: battery, state, GPS quality and accuracy, battery voltage and mow motor temperature. Off by default:
  charge voltage and current, motor controller temperatures, mow motor current and speed.
- **Binary sensors**: emergency stop, charging, rain and whether the GPS has a fix.
- **Battery**: with the MowBite address set and a MowBite that works out its own battery level, the battery is that
  one. It stays put when the mower sets off (OpenMower's drops by a fifth from the voltage alone) and is at 0 % where
  OpenMower sends the mower home.
- **GPS tracker** (`device_tracker`): from the map position and the GPS datum, for zones in automations ("when the
  mower enters the front garden") and the Home Assistant map. It updates at most every 10 s while the mower moves.
- **Docked or on the lawn**: from Home Assistant 2026.10 on, a mower that stands still outside the dock shows as
  idle, not as docked, so an automation for "docked" only fires in the dock.
- **Buttons**: skip an area and reset an emergency stop. The reset is off by default, an emergency stop has a reason
  out at the mower. Only with that button switched on does the card offer the reset too, and it asks before it sends
  it. The question closes by itself after 15 seconds.
- **How far it got**: the area being mowed, how far through it is, the last problem the mower had (a docking retry,
  GPS lost, an emergency stop) and the lawn's area.

</details>

<details>
<summary><b>With a newer OpenMower or the MowBite Planner</b></summary>

- Skip the rest of a path and drop an interrupted job (newer OpenMower).
- With the [MowBite Planner](https://github.com/mkaaaaaay/mowbite-planner) on the mower: the time left for the area
  and the whole job, how long mowing all areas takes, the area left uncut after a job (with a planner of
  interface 8 or later also how much of each area was mowed, in %) with a button to mow just that,
  and the place where the mower came closest to an edge.
- The planning settings (fill pattern, outline loops, mow the leftovers by itself and more), changed only while the
  mower is idle.

</details>

<details>
<summary><b>With the MowBite address set</b></summary>

- The MowBite version, the mower computer's CPU temperature, free memory and storage, whether the schedule is on, its
  last start and the last start it left out (rain, dark, battery low, ...), and the longest blade time on one charge
  in the last 30 days, which gets shorter as the battery ages.
- What MowBite told of its schedule and its statistics is shown for half an hour after its last answer, then these are
  unavailable until it answers again.
- **More values, off at first**: the Wi-Fi signal, the next scheduled start, a mowing calendar with the schedule's
  starts (for calendar triggers, the sprinkler off before the mower starts), the blade time, the distance driven with
  the blade on and in all and the runs, in total and today.
- **Maintenance, off at first**: when the blades and the cleaning are due again, as hours left and as a yes/no for
  reminders, a button each for blades changed and cleaned, and after how many blade hours each is due.
- **The schedule from Home Assistant, off at first**: on or off, skip it when it rains or when rain is forecast, the
  battery level it starts from, skip today and end a pause. These and the maintenance change only that in MowBite,
  the way its own pages do. The rest of the schedule, your plans, stays as it is.

</details>

<details>
<summary><b>Events</b></summary>

All areas done, heading home (with the reason: battery, rain, mow motor too hot or sent home), docked, left the dock,
docking retry, docking or undocking failed, navigation error, mow motor didn't start, GPS lost while mowing,
emergency stop and cleared, fully charged, job dropped, mower started, shut down. On MowBite OS also: mowing not
started, paused and position jumped, each with its reason, obstacle detection stopped seeing or sees again,
mowing started while it can't see, theft alarm and cleared, and the mobile connection changed (mowers with a modem).
From MowBite OS api 101 also: the obstacle detection gets no status during a job or gets it again, the month's
mobile data at 80 % of the limit or used up, docking lined up again, the dock seems moved, the charging contacts want
a look, and the mower going back to OpenMower. From MowBite OS api 105 also: a piece of a path left out (the position
lost there again and again, or by you) and mowed later at the end of the area, all areas done and job dropped with
the pieces left unmowed, from api 107 someone talking over the mower's speaker and stopping, from api 111 waiting
until the sensor behind the mower sees before backing up on a strip, not charging on the dock or charging only slowly
(api 112), from api 115 a kernel update that went back to the kernel from before, from api 140 whether a
firmware update for one of the Tron's boards succeeded, or failed with the reason, and from api 151 when the theft
alarm is turned on, off, or paused, or its settings or code change.

An emergency stop is told once it has lasted 10 seconds, like MowBite's own notifications do it, also one that is on
when Home Assistant starts. A navigation error is told only when the mower doesn't head home right after it
(OpenMower reports one when it's sent home in the middle of a path).

</details>

## The card

Edit a dashboard, add a card and search for MowBite. Its editor (German or English, like Home
Assistant) lists the mower's values to tick for the status, the ones from the MowBite app marked so, and takes any
other entity too:

<p>
  <img src="images/status-entities.png" alt="The status with values added" width="49%">
  <img src="images/editor.png" alt="The card's editor with the mower's values to tick" width="49%">
</p>

The card is MowBite's dashboard: the status with the battery ring, the facts (GPS, speed, progress with the time
left, Wi-Fi, temperatures, and the entities you add), the buttons, the map, and "Today" with what was mowed, the last
runs, a start the schedule left out, maintenance due and the next start. On wide screens the status and the map are
side by side, on phones one below the other. It speaks the language of your Home Assistant user, German or English,
with MowBite's own words. Like in the app some buttons only show when they're of use: "Skip this path" while the
mower mows, "Reset emergency" while an emergency stop is on (with the integration's button for it switched on).
While a mower with a camera mows (MowBite OS), the card shows a camera's live picture (MJPEG) under the map, the one
looking ahead first, then to the sides and the rear, and nothing of it otherwise or while the page is in the
background. A tap opens the camera in Home Assistant. While the connection to Home Assistant is gone, after a restart
for example, the card shows the last state as old and takes no taps, then subscribes anew. Paused, the pause button
becomes "Continue", a tap in the 1.5 seconds after that change is left out, it was meant for the pause. "Pause"
works right after starting. "Pause" and "Go home" also work when Home Assistant hasn't heard from the mower. If
stopping fails, the warning stays on the card until the mower has stopped. Only users who are allowed to control the
mower in Home Assistant can use the buttons.

New in 0.8.5: with several mowers, one card can show each of them. Under "Other mowers to switch to in the card" pick
the others, the card then has a list at its top to switch, like the app's. Each browser keeps its own pick. The
mower's values you added to the status follow the mower picked, one it doesn't have is left out.

<details>
<summary><b>The card in YAML</b></summary>

```yaml
type: custom:mowbite-card
entity: lawn_mower.openmower
mowers:            # other mowers to switch to at the top of the card, each browser keeps its pick
  - lawn_mower.second_mower
map: integration   # integration, app, auto (while it drives), always or never
map_style: app     # app (as set in MowBite), plain or garden
map_height: 260    # pixels, leave it out for a square map like in the app
status: true       # false shows only the map
today: true        # false leaves out "Today" (what was mowed, the last runs, the next start)
leftovers: true    # false leaves out checking the last mow for leftovers (with the MowBite Planner)
theme: frost       # frost (frosted glass), aurora, sunny, openmower, dark, light or auto (like Home Assistant)
blur: true         # false is lighter for older tablets: no blur, no icon animations, and the map follows the mower in steps
camera: true       # false leaves out the camera's live picture while the mower mows
entities:          # more values in the status, any Home Assistant entity, a tap opens it. shown while it has a
                   # value, the mower's driving ones (time left, progress, gps) only while it drives
  - sensor.openmower_position_accuracy
  - entity: sensor.openmower_area_time_left
    name: Time left
hide:              # what the status leaves out: gps, speed, progress, charging, battery, rain, wifi, temperatures
  - temperatures
```

</details>

### The map

![The map in the garden style while the mower drives](images/map.png)

| | |
| --- | --- |
| **Like your MowBite** | The map has the colours, the mower and dock icon, the garden style with the pictures picked for the areas, the real edges and the mower's outline. |
| **Animated icons** | New in 0.8.15: the mower and dock icons animate just like in MowBite while the mower is driving or heading to the dock, and a small symbol shows when it's charging. They stop a few seconds after the mower does, and stay off with `blur: false` or when your device is set to reduced motion. |
| **Pictures from the mower** | With the MowBite address set and a MowBite that serves its pictures (1.4.0-beta.7 and newer) the card takes them from the mower, else the ones that came with the integration. The mower's pictures run in a sandbox of their own, they can't reach Home Assistant. |
| **Garden style without the app** | The pictures go by the areas' names: an area called "tree" or "Baum" gets a tree, "table" a table, "parasol" a parasol. |
| **Decorations** | MowBite's decorations, areas that are only a picture (the beds round the lawn the mower never reaches), are drawn like obstacles, and pictures set by themselves (a grill, a heater) where they stand. The integration leaves both out. |
| **Real size** | With the mower's sizes known the map draws its outline with the blade, and along the track the strip the blade really cut. |
| **What's still to mow** | While mowing, the map shows the rest of the area's plan as a thin dashed line, after a job what was left uncut and the places the mower came too close to an edge. |
| **Zoom and follow** | The map zooms with the buttons, the mouse wheel or two fingers, and moves when dragged. While the mower drives the map follows it, a few metres around the mower. Dragging stops following, the target button starts it again. |

The garden the card worked out is kept in the browser, so it's there right away the next time the page opens, and
worked out again only when the map or the looks change. While it's on its way the map shows only its outlines.

<p align="center">
  <img src="images/phone.png" alt="The card on a phone" width="320">
</p>

## Notifications

The blueprint comes with the integration: after installing and restarting it's under Settings, Automations & scenes,
Blueprints. One you imported by hand before stays as it is. By hand, Import blueprint:

```
https://github.com/mkaaaaaay/mowbite-ha/blob/main/blueprints/automation/mowbite/notify.yaml
```

Make an automation from it, pick the mower's events entity, your phone (with the Home Assistant app) and the events
you want to hear about. Every message has buttons to snooze for an hour or until the next morning. Problems (an
emergency stop, docking failed, a theft alarm) still come then. A switch pauses all of them as long as you like.
Errors and a theft alarm come through as time-sensitive on iOS and with high priority on Android. A blueprint you
have from before doesn't know the newer events (the theft alarm from 0.8.7, the ones of MowBite OS api 101 to 112
from 0.8.8, the kernel update from 0.8.9, firmware updates and theft alarm changes from
0.8.19): import it again to replace the old one.

## How it works

![From the mower over the integration to Home Assistant](docs/how-it-works.svg)

What it reads is what OpenMower and MowBite OS publish on MQTT: `robot_state`, `actions`, `sensors`, `events`,
`position` and `map`. Over the mower's rpc it asks for the plans and the event history when something changes (an area starts, the
mower docks, the map changes), never polled. The track of a job that was already running when Home Assistant started
comes from the mower's position history (OpenMower 1.3 and newer).

## Troubleshooting

| | |
| --- | --- |
| **The card says "configuration error" right after installing** | Reload the page once. The browser still has the page from before the integration was there. |
| **Dashboards in YAML mode** | Add `/mowbite/mowbite-card.js` as a JavaScript module resource yourself, the integration only adds it to dashboards Home Assistant keeps. |
| **The old card after an update** | Restart Home Assistant after updating, then reload the page (on a phone or tablet maybe twice). Behind a reverse proxy that caches, clear its cache for `/mowbite/`. |
| **The mower is unknown, and its sensors are unavailable** | Home Assistant hasn't heard from the mower. Check the broker host and port, and the prefix. The integration keeps trying, a mower that's off (winter, shed) isn't an error. A command to pause it or send it home is still sent if there's a connection, and otherwise fails with an error. Starting it always fails with an error. An automation stops when an action fails. To pause several mowers, target all of them in one action or set `continue_on_error: true`. |
| **"MowBite doesn't answer" under Repairs** | The MowBite address set under Configure didn't answer for 10 minutes while the mower did. MowBite usually runs on the mower on port 8082, for example `http://openmower:8082`. |
| **Home Assistant asks for a login at the mower** | The login of MowBite OS is on, either switched on in the MowBite app or by an update of MowBite OS. The mower then only lets Home Assistant in with an access of its own. If the login has no password yet, open the MowBite app first: it guides you through pressing the key on the mower and setting the password. Then create an access for Home Assistant in the app's login settings and enter it where Home Assistant asks. Until then, the mower is unknown, and automations can neither pause it nor send it home: both fail with an error. |
| **"The mower has a new key"** | The encrypted connection ends at a different key than before. This is normal after MowBite OS was reinstalled or the mower's computer was replaced: create a new access for Home Assistant in the app's login settings and enter it. If neither is the case, first check whether another device is using the mower's address. |
| **"The connection isn't encrypted" under Repairs** | The mower offers an encrypted connection, but Home Assistant can't use it. Usually a firewall or a separate network blocks port 8443 on the mower. Home Assistant keeps using the unencrypted connection and tries again every ten minutes. |
| **"Can't be reached over the encrypted connection" under Repairs** | The mower is there, but its encrypted connection doesn't answer. Home Assistant doesn't go back to an unencrypted one by itself, so it gets nothing from the mower. Restart the mower, and check whether a firewall blocks port 8443. The emergency stop button still works. |
| **Mower switched back from MowBite OS to OpenMower** | Starting with 0.8.11, the schedule and statistics come from MowBite again automatically once the mower is connected. OpenMower before 1.1.0 doesn't identify itself. In that case, remove the mower from the integration and add it again. |
| **Asking for help or reporting a bug** | On the integration's page, the three dots, Download diagnostics, and attach the file. It has what the mower and MowBite told the integration, without logins and without where your garden is. |

## Development

The tests run against Home Assistant's own test tools:

```
pip install -r requirements_test.txt
pytest
```

The card's pictures (`mowbite-art.js`) and its dashboard logic and looks (`mowbite-app.js`) are built from MowBite's
own sources:

```
node scripts/build-art.mjs <path to MowBite>
```

## The MowBite project

- [MowBite](https://github.com/mkaaaaaay/mowbite): the app on the mower, with live dashboard, map editor, recording
  areas by driving, schedule and history. Also on
  [Google Play](https://play.google.com/store/apps/details?id=io.github.mkaaaaaay.mowbite).
- [MowBite OS](https://github.com/mkaaaaaay/mowbite-os): the software that runs the mower: positioning, mowing,
  docking and updates.
- [MowBite OS installer](https://github.com/mkaaaaaay/airseekers-tron-installer): puts MowBite OS on an Airseekers Tron over
  USB and takes it back to the vendor system.
- [MowBite Planner](https://github.com/mkaaaaaay/mowbite-planner): the mowing planner, it keeps the whole mower away
  from edges and obstacles, not just its middle.
- [mowbite-releases](https://github.com/mkaaaaaay/mowbite-releases): the signed release files of MowBite OS.
- [MowBite Updater](https://github.com/mkaaaaaay/mowbite-updater): keeps OpenMower, MowBite and the planner up to
  date on OpenMower mowers.
- [MowBite Discord](https://discord.gg/VpPFRx9Ce4): questions, test reports and news.

## License

Copyright 2026 mkay

[GNU Affero General Public License v3.0](https://www.gnu.org/licenses/agpl-3.0.html) (AGPL-3.0-only), see
[LICENSE](LICENSE). You may use, change and pass on MowBite for Home Assistant, also commercially, as long as what you
pass on or offer over a network stays under the same license with its source. For terms other than the AGPL a separate
license is available from the licensor, for contact see the profile of [mkaaaaaay](https://github.com/mkaaaaaay). With
a contribution you give the licensor the right to use it under any terms as well, commercial ones too, and you confirm
that you may do so. MowBite for Home Assistant comes without any warranty.

- `mowbite-art.js` and `mowbite-app.js` in `custom_components/mowbite/frontend` and `mower_models.json` are built from
  the sources of the [MowBite app](https://github.com/mkaaaaaay/mowbite) and keep the license of the app version they
  are built from, named at their top. Both scripts hold [clipper-lib](https://www.npmjs.com/package/clipper-lib)
  (Clipper by Angus Johnson, Boost Software License 1.0, with a part of jsbn by Tom Wu under its own license).
