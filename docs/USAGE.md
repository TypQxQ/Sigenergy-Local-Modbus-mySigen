<div align="center">

<img src="https://raw.githubusercontent.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/main/custom_components/sigen_mysigen/brand/icon.png" alt="" width="96" />

# The full guide

**Every entity and control, and how each change is checked.**<br>
New here? Start with the [README](../README.md).

📊 [Entities](#-entities) · 🔋 [Modules](#-battery-modules) · 🔋 [Overrides](#-battery-overrides) · ⚙️ [Settings](#️-settings-that-stay) · 🔌 [Off-grid](#-disconnecting-from-the-grid) · 🚗 [DC charger](#-dc-charger) · 🔋 [AC charger](#-ac-charger) · 💡 [Smart loads](#-smart-loads) · 📅 [Planned loads](#-planned-loads) · 💰 [Prices](#-electricity-prices) · ☀️ [PV names](#️-pv-string-names) · 🛡️ [Safety](#️-how-changes-are-checked) · 🩺 [Help](#-troubleshooting)

</div>

---

## 📊 Entities

Everything appears on your existing **Sigen Plant** device. mySigen is read every 15 to 60 seconds (chosen at setup, changed under **Reconfigure**); for anything fast, keep using the Modbus entities.

Every name ends with **(mySigen)**, in every language, so you can tell these apart from the Modbus entities. With default Home Assistant naming settings, a new entity ID typically ends in `_mysigen`, for example `sensor.sigen_plant_battery_override_mode_mysigen`. Your entity ID settings can change the rest, and Home Assistant adds `_2` when an ID is already taken. Entities you already have keep their IDs. The tables below leave the suffix out.

Names follow the **Entity name language** of Sigenergy ESS, so both read the same on the plant device. To use another language for these, pick **Automatic** (the Home Assistant server language) or a language under **Reconfigure**. Changing it reloads the connection; entity IDs and names you set yourself are kept.

<sub>✅ on from the start · ⬜ disabled until you enable it</sub>

| | Entity | What it shows |
| :-: | --- | --- |
| | **Battery override** | |
| ✅ | Battery override active | On while an override runs, whoever started it |
| ✅ | Battery override mode | Charging, discharging, hold battery or self-consumption |
| ✅ | Battery override end time | When the running override stops by itself |
| ✅ | Last override command result | How the last start or stop from Home Assistant ended |
| ✅ | Last update | When mySigen last answered |
| | **Gateway** | <sub>only with a Sigenergy Gateway</sub> |
| ✅ | Gateway grid current phase A, B, C | Load on each main fuse. Only where Sigenergy ESS doesn't read it, see [below](#grid-voltage-and-current) |
| ✅ | Gateway grid voltage phase A, B, C | Whether the grid is back during a power cut. Only where Sigenergy ESS doesn't read it, see [below](#grid-voltage-and-current) |
| ✅ | Gateway firmware, model | What the Gateway reports about itself |
| ⬜ | Gateway grid voltage phase A, B, C, 1-min max / min | Highest and lowest voltage in the past minute: short peaks and dips between two readings |
| ⬜ | Gateway grid phase sequence | Whether the phases are wired in the expected order |
| ⬜ | Generator voltage, current and power per phase, total power, frequency, contactor | A generator on the Gateway; shown on every Gateway, so off by default |
| | **DC charger** | <sub>only when mySigen lists one</sub> |
| ✅ | Current DC charging mode | The charging mode in use: how the charger decides when to charge |
| ✅ | Current DC charge limit | The car's charge level where charging stops |
| ✅ | Power from EV allowed (V2X) | Whether the car may power the home |
| ✅ | DC battery boost | Whether the home battery helps charge the car |
| ✅ | Current DC battery boost cut-off | The home battery level where battery boost stops |
| | **AC charger** | <sub>only when mySigen lists one</sub> |
| ✅ | Current AC charging mode | Charge now at full power, on solar surplus only, or let Sigen AI decide |
| ✅ | AC battery boost | Whether the home battery helps charge the car |
| ✅ | Current AC battery boost cut-off | The home battery level where battery boost stops |
| ✅ | AC charging session energy | kWh charged in the current session, or the last one after it ends; starts again at 0 with the next session. Not for the Energy dashboard: use the charger's total energy from Sigenergy ESS for that |
| | **Storm Watch** | <sub>only where mySigen shows Storm Watch for your plant</sub> |
| ✅ | Storm Watch alert | On while Storm Watch lists a weather alert that hasn't ended. Storm Watch then charges the battery full and holds it there. The attributes show the `weather`, when charging starts (`charging_start`), the weather's `onset` and the alert's `end`, whether the battery is `charged_full`, and whether Storm Watch is switched on (`storm_watch_enabled`). Read every ten minutes. |
| | **Electricity prices** | <sub>read-only, also with control off</sub> |
| ✅ | Electricity buy price | What one kWh from the grid costs right now, see [Electricity prices](#-electricity-prices) |
| ✅ | Electricity sell price | What one kWh sent to the grid pays right now |
| | **Peak shaving** | <sub>read-only, also with control off</sub> |
| ✅ | Peak shaving active | On when peak shaving is switched on in the app. The attributes show the `reserved_soc` (%), how many `time_slots` there are, and each slot in `slots`: its `days` (mySigen's day numbers 1 to 7), `start`, `end` and grid limit `limit_kw`. Read every ten minutes. To change it, see [Settings that stay](#️-settings-that-stay). |

> [!NOTE]
> Grid frequency, grid connection state, power, energy, smart load readings and the charger's own readings are left out on purpose: Sigenergy ESS already has them.

### Grid voltage and current

On plants with Modbus V2.10, Sigenergy ESS 2.1.0 and later reads the grid voltage and current of each phase locally, so the add-on's six sensors are duplicates there. The add-on compares the readings themselves, not the firmware version:

- **You already have the six sensors:** a repair notice under **Settings → System → Repairs** lists each one with the Sigenergy ESS sensor that replaces it. Enable the ones you want (they are disabled at first), change your dashboards and automations, then choose **Remove the six mySigen sensors** in the notice. Only then are they removed. To have them stay for good, choose **Keep them and ignore this notice**: it does not come back, also after updates. You can still find it among the ignored repairs. History isn't moved.
- **New connection:** the six aren't added.
- **Sigenergy ESS has no such readings on your plant:** nothing changes.

The 1-minute max and min, the phase sequence and the generator readings stay in the add-on, because Modbus doesn't have them. To get the six back, delete the connection and add it again on a plant where Sigenergy ESS doesn't read them.

## 🔋 Battery modules

Sigenergy ESS reads each inverter's battery as a whole. mySigen also knows each **battery module**, so every module gets a device of its own, **Sigen battery module 1**, 2 and so on, listed under this add-on and connected via its inverter. They appear by themselves when mySigen lists modules, and go away when you remove the add-on.

| | Entity | What it shows |
| :-: | --- | --- |
| ✅ | State of charge | The module's own charge level |
| ✅ | Total energy discharged | Lifetime discharge of the module, in kWh; for warranty throughput |
| ✅ | Average cell temperature | Average over the module's cells |
| ✅ | Average cell voltage | Average over the module's cells |
| ✅ | Rated capacity | The module's capacity on paper, e.g. 8.06 kWh |
| ⬜ | Power | The module's charging or discharging power; negative while discharging |
| ⬜ | Pack voltage | The module's voltage as mySigen reports it |
| ⬜ | Heating status | Whether the module is heating itself |

The device also shows the model and firmware. To keep the request count low, one module is read per poll, and each module is read again about every five minutes; with many modules or a long polling interval it takes longer. Model, firmware and rated capacity are read once a day.

> [!NOTE]
> Total energy discharged moves in steps of 10 kWh, as mySigen reports it in MWh with two decimals.

## 🔋 Battery overrides

An override makes the battery do **one thing for a set time**, then hands back to Sigen AI by itself, even if Home Assistant is down. Needs **Allow battery control**.

### On a dashboard

| | Control | Type | What it does |
| :-: | --- | --- | --- |
| 🎯 | Next override mode | Dropdown | What the battery should do; [options below](#what-the-battery-can-do). Sends nothing. |
| ⏱️ | Next override duration | Number, min | 1 to 1440 minutes (24 hours), as in the mySigen app. Sends nothing. |
| ⚡ | Next override power limit | Number, kW | Cap for charging or discharging; **0 = no limit**. Not used for hold battery or self-consumption. Disabled by default. Sends nothing. |
| ▶️ | Start battery override | Button | Starts the chosen override right away. |
| ⏹️ | Stop battery override | Button | Ends the running override right away, even one started in the app. |

#### What the battery can do

The options of the **Next override mode** dropdown. Automations use the key as `mode`.

| Option | Key | What happens |
| --- | --- | --- |
| 🛑 Hold battery | `hold_battery` | The battery keeps its charge; the home runs on solar and grid |
| ⬆️ Charge battery | `charging` | The battery charges, from the grid if solar isn't enough |
| ⬇️ Discharge battery | `discharging` | The battery supplies the home and can export |
| ☀️ Use my own solar first | `self_consumption` | Solar and battery are used before the grid |

### In an automation

```yaml
action: sigen_mysigen.start_battery_override
data:
  mode: charging      # a key from the table above
  duration: 60        # 1 to 1440 minutes
  power_limit: 3.5    # optional, kW
```

Stop it with the action `sigen_mysigen.cancel_battery_override`. The keys are the same in every language, and a failed action raises an error your automation can catch.

### Stored power limits

Sigenergy ESS 2.1 has a switch **Apply ESS and PV limits in all EMS modes**. According to Sigenergy's Modbus document, the battery charging and discharging limits stored in Sigenergy ESS then apply in every mode, so they may also hold back an override. If an override runs slower than you asked, check that switch and those limits. This combination has not been tested yet.

### What you'll see

A start is refused, with nothing sent, while another override runs or while Remote EMS is on (or can't be read). **Last override command result** then shows:

| | Result | Meaning |
| :-: | --- | --- |
| ✅ | Confirmed | The plant shows the requested state |
| ⛔ | Refused | Nothing was changed |
| ❓ | Outcome unknown | The answer was lost; the request was **not** sent again |
| ⚠️ | Not confirmed | mySigen accepted it, but the plant doesn't show it |
| ➖ | Nothing to cancel | No override was running |

> [!TIP]
> Charging from or discharging to the grid can cost or earn money, depending on your tariff. An override can't choose solar or grid first; use the Remote EMS modes in Sigenergy ESS for that. And you can always stop an override in the mySigen app.

## ⚙️ Settings that stay

Unlike overrides, these **stay until you change them back**. Need **Allow battery control**; disabled until you enable them.

| | Control | Type | What it does |
| :-: | --- | --- | --- |
| 🧠 | Operating mode | Dropdown | Sigen AI, self-consumption, time of use or full feed-in, as far as your plant offers them, and the custom profiles you made in the mySigen app, by name. A profile you add or rename in the app appears within about an hour; two with the same name also show their number. Not yet known: whether mySigen shows a profile only to the account that made it, so one made with your app account may be missing if the add-on signs in with another. Switching to a profile has not been tried on a real plant yet. While the plant runs in a mode you can't choose here, such as Remote EMS, that mode is shown; the `mode_code` attribute has mySigen's number for it. Refused while Remote EMS is on. |
| ↗️ | Allow battery export to grid | Switch | On: the battery may export to the grid. Off: only solar is exported. The `in_effect` attribute shows what applies, as an installer setting can override it. Without a value it shows unknown, and `unknown_reason` says why. |
| 📉 | Peak shaving | Switch | The battery helps keep grid power under the limit. Needs a time slot in the schedule. |
| 🎚️ | Peak shaving grid limit | Number, kW | The limit, when the schedule has exactly one time slot. With none or several it shows unknown, the `time_slots` attribute says how many there are and `unknown_reason` says why: set up one slot, or change several, in the app. |
| 🪫 | Peak shaving reserved battery level | Number, % | The battery level mySigen keeps for peak shaving, as in the app. It applies to the whole schedule. Only this changes; the rest of the schedule is sent back as it was read. |
| 🎯 | Sigen AI strategy preference | Dropdown | Profit Max, Balanced Energy or Self-use First, as in the app. Only in Sigen AI mode: in any other mode, Remote EMS included, it is unavailable and a change is refused. It never changes the operating mode or vacation mode. |
| 🏖️ | Sigen AI vacation mode | Switch | Tells Sigen AI you are away, like the vacation mode switch in the app. Only where the app offers it, and only in Sigen AI mode: in any other mode, Remote EMS included, it is unavailable and a change is refused. It never changes the operating mode. |
| 🔌 | Max grid connection current | Number, A | The most current per phase the plant draws from the grid, as in the app's *Grid Settings*. Unknown while no limit is set. Setting it also switches the limit on; switch it off in the app. It can't go above the installer's limit, shown in the `installer_limit` attribute. |

<sub>Read every ten minutes, so a change made in the app can take that long to appear here. Apart from peak shaving, which **Peak shaving active** also shows, a setting is read only while a control that needs it is enabled. After you enable one, Home Assistant reloads the connection within about half a minute and the value appears.</sub>

### Why a setting is unknown

**Allow battery export to grid** and **Peak shaving grid limit** show *unknown* when they have no value, with the reason in the `unknown_reason` attribute:

| `unknown_reason` | What it means |
| --- | --- |
| `not_read_yet` | Home Assistant has just started. It is read at the next update. |
| `read_failed` | mySigen didn't answer. It is read again within ten minutes. |
| `not_allowed` | The account may not read it. Share the system with **View and Edit** in the mySigen app. |
| `not_reported` | mySigen answered without this value. |
| `no_time_slot` | Limit only: the peak shaving schedule has no time slot. Set one up in the app. |
| `several_time_slots` | Limit only: the schedule has more than one time slot. Change the limits in the app. |
| `limit_not_reported` | Limit only: the time slot has no limit. |

They are unavailable only when mySigen can't be reached at all.

## 🔌 Disconnecting from the grid

**Disconnect from grid** is a switch that takes the home off the grid, so it runs on battery and solar alone; switching it off connects it again. To get it, you need a Sigenergy Gateway, and both **Allow battery control** and **Allow disconnecting from the grid**, chosen at setup or under **Reconfigure**. The switch then starts disabled: enable it in the entity settings.

> [!WARNING]
> **Off the grid, the battery drains.** When it's empty, the home loses power until you reconnect.

Before anything is sent, all of these must agree:

- ☑️ mySigen offers the switch right now, as it does in the app.
- ☑️ The plant is settled on the grid (to disconnect), or off the grid after a manual disconnect (to reconnect).
- ☑️ The Sigenergy ESS **Grid connection status** sensor says the same.

During a grid outage the plant reconnects by itself, so reconnecting is refused then. The `grid_connection` attribute shows `on_grid`, `going_off_grid`, `off_grid` or `returning_to_grid`.

## 🚗 DC charger

When mySigen lists a DC charger, its sensors appear by themselves. With **Allow battery control** on, you also get these, disabled until you enable them:

| | Control | Type | What it does |
| :-: | --- | --- | --- |
| 🔀 | DC charging mode | Dropdown | Charge now at full power, charge on solar surplus only, or charge and let the car supply power (V2X) |
| ☀️ | Surplus solar goes first to | Dropdown | DC charger or battery: which of them gets surplus solar first, as **Solar Source Priority** in the app. It applies to the whole plant. Unavailable unless mySigen lists both |
| 🔝 | DC charge limit | Number, % | Charging stops when the car reaches this charge level |
| 🔒 | Minimum EV charge for V2X | Number, % | The car stops supplying power at this level, so at least this much stays in the car |
| 🏠 | Allow power from EV (V2X) | Switch | Allow or block the car powering the home, no Remote EMS needed |
| 🔋 | Allow DC battery boost | Switch | The home battery helps charge the car, down to the cut-off level |
| 🔒 | DC battery boost cut-off | Number, % | Battery boost stops when the home battery reaches this level |

Start and stop charging and the power limits stay in Sigenergy ESS. These settings exist only in mySigen, so they also work while Remote EMS is on. They are read every ten minutes, so a change made in the app can take that long to show. A charger confirms a change a few seconds later than the plant, so a change waits up to about ten seconds for it. A charge level outside what the charger allows is refused; the charge limit and the battery boost cut-off share the levels mySigen allows for the plant. Where mySigen gives no limits, 0 to 100 % applies to those two and 20 to 100 % to the V2X minimum, as in the mySigen app.

> [!NOTE]
> **Tried on two chargers so far.** Changing the charging mode, battery boost and its cut-off is confirmed on a real charger, and the V2X state reads correctly. The charge limit, V2X minimum and V2X switch have not been confirmed yet. Have a DC charger? [Help test it →](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38)

> [!IMPORTANT]
> **Surplus solar goes first to** is confirmed on one plant while charging. mySigen takes this setting only together with the rest of the plant's energy profile, such as export and import limits. The add-on reads the profile right before a change, sends it back with only the order changed, and reads it again. If any other setting differs afterwards, you get an error that names it. Don't change other plant settings in the app at the same moment.

## 🔋 AC charger

When mySigen lists an AC charger, its sensors appear by themselves. With **Allow battery control** on, you also get these, disabled until you enable them:

| | Control | Type | What it does |
| :-: | --- | --- | --- |
| 🔀 | AC charging mode | Dropdown | Charge now at full power, charge on solar surplus only, or let Sigen AI decide, as far as the charger offers them |
| 🔋 | Allow AC battery boost | Switch | The home battery helps charge the car, down to the cut-off level |
| 🔒 | AC battery boost cut-off | Number, % | Battery boost stops when the home battery reaches this level |
| ⚡ | Allow AC charging from grid | Switch | The car may also be charged from the grid, up to the max grid power below. mySigen needs a power to switch it on, so set that first |
| 🎚️ | AC charging max grid power | Number, kW | The most grid power for the car, up to 22 kW. While grid charging is off, mySigen forgets it: the add-on then keeps the value in Home Assistant, sends nothing, and uses it when you switch grid charging on |
| 🔀 | AC charging phases | Dropdown | 1 phase, 3 phases, or automatic switching between them, as far as the charger offers them |

Start and stop charging, the power limits and the charger's own readings stay in Sigenergy ESS. Charging mode, battery boost and grid charging exist only in mySigen, so they also work while Remote EMS is on. The cut-off takes the levels mySigen allows for the plant, as in the app, or 0 to 100 % when it reports none. Everything is read every ten minutes, so a change made in the app, and the session energy, can take that long to show.

**AC charging phases** follows the app's own rules. A change is refused, with nothing sent, when:

- the charger is charging, or mySigen doesn't say whether it is: stop it first. Only the automatic switching itself can be turned on or off meanwhile;
- you choose automatic while the charging mode is *Charge now at full power*;
- you choose 1 phase and mySigen doesn't know which phase is metered: choose 1 phase in the app the first time.

The phases need a read of their own every ten minutes, so they are only read while the dropdown is enabled.

> [!NOTE]
> **Tried on one charger.** Changing the charging mode is confirmed. Switching battery boost on was accepted but not applied while the charger was in Sigen AI mode. Boost in the other modes, the cut-off, the two grid charging controls and the phases have not been tried. Have an AC charger? Change one thing, check the app, and [tell us →](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38)

## 💡 Smart loads

A smart load is an appliance, such as a water heater, on one of the SigenStor's or the Gateway's own load ports, or a device of another make that you paired with mySigen, such as a Shelly relay. You set it up in the mySigen app. Each one gets a read-only mode sensor, also with control off, and with **Allow battery control** on also a mode select and a switch. All are disabled until you enable them:

| | Control | Type | What it does |
| :-: | --- | --- | --- |
| 💡 | Smart load *name* current control mode | Sensor | `auto` or `manual`, as the mySigen app sets the load's control. Unknown for any other mode mySigen reports, whose code is in `mode_code`. The attributes also show the `port`, whether it is `attached_to` the `sigenstor` or the `gateway`, or is a `third_party` device without a port, and whether the load is `switched_on`. Read every ten minutes while the sensor is enabled. Works with control off. |
| 💡 | Smart load *name* control mode | Select | Sets the load's control to `auto` or `manual`, like the app. Needs **Allow battery control**. A load in a mode this add-on doesn't know is left alone and the change is refused. |
| 💡 | Smart load *name* | Switch | Switches the load on or off, like its switch in the mySigen app. *Name* is the name you gave the load in the app. Needs **Allow battery control**. |

The switch works while the load is under manual control in mySigen, which is when the app shows its switch; otherwise it is refused and nothing is sent. Set the mode select to `manual` first. Remote EMS doesn't switch smart loads, so the switch also works while Remote EMS is on. The attributes show the `port`, what it is `attached_to` (`sigenstor`, `gateway` or `third_party`), and whether the load is under `manual_control`.

While a switch is enabled, the states are read at every update, so a change made in the app shows within one update interval. Otherwise they are read every ten minutes while a mode sensor or select is enabled, and not at all while neither is. A load you add or remove in the app appears or goes within an hour. Power and energy of smart loads on Sigen ports stay in Sigenergy ESS; for a paired Shelly, use Home Assistant's own Shelly integration.

**Shelly and other paired devices.** Once a Shelly is paired with mySigen, Sigen decides its state: switch it in the Shelly app or Home Assistant's own Shelly integration, and Sigen switches it back, also in manual mode. The smart load switch here changes it in mySigen instead, so it stays. A Shelly that isn't paired with mySigen doesn't appear here; control that one directly. mySigen switches a load by its number alone, so a paired device that shares its number with another load is left out.

> [!NOTE]
> **Tried on one plant so far.** Paired Shelly devices are new in 0.2.0 and follow one user's own test. Have a smart load? [Help test it →](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38)

## 📅 Planned loads

Tell Sigen AI in advance about a large load, such as charging the car at 02:00, so it can plan the battery for it. This is **Spike Load** in the mySigen app. It is **only a forecast**: no appliance is started, so start the load yourself, for example in the same automation.

```yaml
action: sigen_mysigen.add_planned_load
data:
  type: car_charging
  start: "2026-12-26 02:00:00"  # local time, on a quarter of an hour
  duration: 180                 # minutes, in steps of 15
  power: 11                     # kW
response_variable: planned      # optional: planned.event_id removes it again
```

| Action | What it does |
| --- | --- |
| `sigen_mysigen.add_planned_load` | Adds a load. The same load at the same time isn't added twice. Only in Sigen AI mode, and it must end by midnight tomorrow, as in the app. Needs **Allow battery control**. |
| `sigen_mysigen.remove_planned_load` | Removes the load with that `event_id`, also one added in the app. Works in any mode. Needs **Allow battery control**. |
| `sigen_mysigen.get_planned_loads` | Returns the list in `loads`, with each load's `event_id`, `type`, `start`, `end`, `duration` and `power`. Works with control off. |

The types are `car_charging`, `heat_pump`, `hot_water`, `floor_heating`, `heating_and_cooling`, `air_conditioner`, `pool_pump`, `washing_machine`, `tumble_dryer`, `dishwasher`, `oven` and `other`. A type that can only be chosen in the app is listed without a `type`, with its number in `type_code`.

Planned loads are read only when you use one of these actions, so they add no regular reads.

> [!NOTE]
> **Only the list has been read on a real plant.** Adding and removing a load haven't been tried, and it isn't known how much Sigen AI changes its plan for such a load. The requests were found by [hanskusters/home-assistant-sigencloud](https://github.com/hanskusters/home-assistant-sigencloud).

## 💰 Electricity prices

**Electricity buy price** and **Electricity sell price** show what one kWh costs and pays right now, from the tariff set up in the mySigen app. To see your cost in Home Assistant, open the Energy dashboard's settings, edit your grid consumption (from Sigenergy ESS), choose **Use an entity with current price** and pick the buy price. Do the same with the sell price for the energy you return.

- Home Assistant then works out the cost from the energy Modbus measures. A fixed daily fee isn't included, so the total can differ from the one in the app.
- mySigen gives a list of prices for the day. The add-on reads it about once an hour and changes price by itself in between. If the list ends before the day does, it is read every ten minutes instead, and the sensors are unavailable for the time it doesn't cover. Nothing is read while both sensors are disabled.
- mySigen's list doesn't name a currency. The unit uses the currency set in Home Assistant, so check that it is the one your tariff uses.
- The sensors are *unknown* when no tariff is set up in the app, and unavailable when mySigen's list doesn't cover the moment or couldn't be read.

> [!NOTE]
> **Read on one plant so far**, where the list covered the whole day. Compare the prices with the app before you rely on them. The request was found through [tomhollander/SigCompanion](https://github.com/tomhollander/SigCompanion).

## ☀️ PV string names

Names you give your PV strings in the mySigen app, such as *Rear roof*, are sent to Sigenergy ESS, which uses them as the names of its PV string devices. Their entities follow, so *Sigen Inverter PV1 Voltage* reads *Rear roof Voltage*. No control is needed for this.

This needs Sigenergy ESS 2.1.2 or later. With an older version no names are sent, and everything else works as usual.

- **Your own names win.** A PV string device you renamed in Home Assistant keeps your name. Clear it to get the name from the app.
- **Names from earlier versions.** Before 0.2.0 the add-on renamed the devices itself. Those names are handed over to Sigenergy ESS once, so that they follow later changes in the app. Until then they stay as they are.
- **Nothing else changes.** Entity IDs, history and the devices themselves stay as they are.
- **Removing a name** in the app, or removing this add-on, gives the device back its default name, unless you renamed it yourself.

Names are read when the connection starts and once an hour. The app has names for up to four strings per inverter.

## 🛡️ How changes are checked

Every change, from every control, follows the same four rules:

| | Rule | Meaning |
| :-: | --- | --- |
| 1️⃣ | **Allowed** | Control is switched on, and the mySigen system was matched to your plant. |
| 2️⃣ | **Fresh** | The current value is read first. Already set? Nothing is sent. |
| 3️⃣ | **Once** | Sent exactly once, never repeated, not even after a lost answer. |
| 4️⃣ | **Confirmed** | Read back; it only counts when the plant shows it. |

When mySigen asks for fewer requests, the add-on pauses and refuses changes until the pause is over. If mySigen accepts a change but doesn't show it yet, the result says so and the setting is read again at the next update.

### Remote EMS

While Remote EMS is on in Sigenergy ESS, an external controller is in charge of the battery. What the add-on does then:

| Refused | Still works |
| --- | --- |
| Battery overrides, operating mode, Sigen AI strategy and vacation mode, and adding a planned load (these need Sigen AI mode) | Battery export, peak shaving and max grid connection current: mySigen-only settings that Modbus can't change. Also disconnecting from the grid (with its own checks), the DC and AC charger settings, smart loads, and listing or removing planned loads |

Turning Remote EMS off can leave the plant in self-consumption instead of the mode it had before. This automation brings Sigen AI back. Enable **Operating mode** first, and replace both entity IDs with your own:

```yaml
triggers:
  - trigger: state
    entity_id: switch.your_remote_ems_switch
    from: "on"
    to: "off"
    for: "00:00:30"
actions:
  - action: select.select_option
    target:
      entity_id: select.your_operating_mode_mysigen
    data:
      option: sigen_ai
```

Leave it out if you want another mode after Remote EMS.

## ⚠️ Limitations

- **Unofficial interface.** Sigenergy hasn't approved it, and a mySigen update could stop sign-in.
- **Tested on a few plants** in Europe and Australia, all with a Gateway and one with a DC charger. Systems without a Gateway and other regions and models are untested.
- **One system per account.** If the account starts opening a different system, the connection reloads and checks it against your plant again.
- **Nine of eleven languages** still need a native speaker's review.
- **Your password and sign-in are stored** in Home Assistant so it can sign in again, also after a restart. Home Assistant backups contain them too, so keep those safe.

## 🩺 Troubleshooting

| Symptom | What to do |
| --- | --- |
| Entities unavailable, Modbus fine | mySigen is unreachable or limiting requests. Wait; Modbus is unaffected. |
| mySigen asks for an emailed code | Enter it in Home Assistant when you add the connection or are asked to sign in again. The sign-in is then kept, so a restart normally needs no new code. |
| Repair: *belongs to a different system* | The inverter, sharing or account changed. Reconfigure with an account that has access. |
| Repair: *not allowed to read* | Share the system with the account with **View and Edit** in the mySigen app. |
| Repair: *Sigenergy ESS now has the grid voltage and current sensors* | See [Grid voltage and current](#grid-voltage-and-current). |
| Battery export or the peak shaving grid limit shows *unknown* | The `unknown_reason` attribute says why, see [Why a setting is unknown](#why-a-setting-is-unknown). |
| A change was refused | The message says why. Nothing was sent. |
| A confirmed change doesn't show in the app | An app page that was already open shows what it loaded. Leave the page and open it again. |
| No Storm Watch alert sensor | mySigen shows Storm Watch only in some regions. The sensor appears when it does for your plant. |

Reporting a problem? Download the diagnostics from the connection's menu first; they contain no password, email, token, station ID or serial numbers. To remove the add-on, delete the connection; your Modbus plant is untouched.

---

<div align="center">

🏠 [README](../README.md) · 🗺️ [Roadmap](PLAN.md) · 🧪 [Join the test](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38) · 🐛 [Report a problem](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/issues)

</div>
