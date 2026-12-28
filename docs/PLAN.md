<div align="center">

<img src="https://raw.githubusercontent.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/main/custom_components/sigen_mysigen/brand/icon.png" alt="" width="96" />

# Roadmap

**What works today, what needs your help, and what comes next.**

![Working and tested](https://img.shields.io/badge/working_%26_tested-9-2ea44f?style=for-the-badge)
![Needs testers](https://img.shields.io/badge/needs_testers-13-f0a500?style=for-the-badge)
![Planned](https://img.shields.io/badge/planned-1-0969da?style=for-the-badge)

<sub>Updated 28 December 2026 · version 0.3.0b1</sub>

</div>

---

## ✅ Working and tested

| | Feature | What you get |
| :-: | --- | --- |
| 🔋 | **Battery overrides** | Hold, charge, discharge or self-consumption for 1 min to 24 h, with an optional power limit |
| ⚙️ | **Operating mode** | Sigen AI, self-consumption, time of use, or full feed-in |
| ↗️ | **Battery export** | Allow or block the battery sending power to the grid |
| 📉 | **Peak shaving** | On or off, the grid limit to stay under, and the whole schedule read-only |
| 📈 | **Gateway readings** | Voltage peaks and dips, phase order; grid voltage and current per phase where Sigenergy ESS doesn't read them |
| 🔋 | **Battery modules** | Charge level, power, cell temperature and voltage, lifetime discharge, model and rated capacity per module |
| ☀️ | **Surplus solar priority** | The DC charger or the battery first; confirmed on one plant while charging |
| 🔌 | **Disconnect from the grid** | Off the grid and back on again, with a Gateway |
| 🌍 | **Eleven languages** | Following the plant's entity name language |

<sub>Tested on a few plants in Europe and Australia, all with a Gateway, one with a DC charger.</sub>

## 🧪 Working, needs testers

| | Feature | What is missing |
| :-: | --- | --- |
| 🚗 | **DC charger** | Charging mode, battery boost and its cut-off are confirmed on one charger and V2X reads correctly; the charge limit, V2X minimum and V2X switch still need a charger |
| 🗂️ | **Custom profiles** | New in 0.2.0: choose the app's own profiles as operating mode; one tester sees them all, but nobody has reported switching to one, and it is unknown whether profiles are shared between accounts |
| 🪫 | **Peak shaving reserved level** | New in 0.2.0: change the battery level kept for peak shaving; tried on one plant only |
| 🔋 | **AC charger** | Changing the charging mode is confirmed on one charger; battery boost was not applied in Sigen AI mode, and boost in other modes, the cut-off and grid charging (new in 0.2.0) are untried, as is choosing 1 phase, 3 phases or automatic (new in 0.3.0) |
| 📅 | **Planned loads** | New in 0.3.0: tell Sigen AI in advance about a large load; the list has been read on one plant, but adding and removing are untried, and it is unknown how much Sigen AI adapts |
| 💰 | **Electricity prices** | New in 0.3.0: the buy and sell price now, for the Energy dashboard; read on one plant, not yet compared with the app |
| 💡 | **Smart loads** | On/off switches and Auto/Manual control for SigenStor and Gateway ports, each tried on one plant only, and from 0.2.0 for Shelly devices paired with mySigen, which need testers |
| 🎯 | **Sigen AI strategy preference** | Profit Max, Balanced Energy or Self-use First; tried on one plant only |
| 🏖️ | **Sigen AI vacation mode** | A switch, as in the app; switched on one plant only |
| 🌪️ | **Storm Watch** | An alert sensor; no plant with Storm Watch has been read yet |
| ☀️ | **PV string names** | The app's names, sent to Sigenergy ESS, which names the devices; needs 2.1.2 or later; tried on one plant with names set by hand, not with names from the app |
| 🔁 | **Grid sensors handed to Sigenergy ESS** | New in 0.2.0: a repair notice where Modbus V2.10 has the same readings; removal confirmed on one real plant, keeping them is untried |
| ✉️ | **Emailed sign-in code** | New in 0.2.0: enter the code when mySigen asks for one; no account that gets one has been tried |
| 🗺️ | **Other systems** | Other regions, models, firmware, and systems without a Gateway |
| 🗣️ | **Translations** | Nine of the eleven languages need a native speaker |

> [!TIP]
> **Have one of these?** [Join the test →](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38) Even a diagnostics file helps, before you change anything.

## 📋 Planned

Session duration and per-phase charger values are not in mySigen's answers.

## 💭 Not planned yet

Ideas that need more information about how mySigen handles them:

`charging schedules` · `timed V2X sessions` · `Sigen AI forecast` · `charger firmware`

## 🚫 Won't be added

| Feature | Why |
| --- | --- |
| Choosing solar or grid first for an override | mySigen's override has no such option. Use the Remote EMS modes in Sigenergy ESS. |
| Price windows | Dropped |
| Reactive power, power factor, per-phase setpoints | mySigen has no way to set them |
| Anything Sigenergy ESS already does | No duplicates: Modbus keeps power and energy readings, grid frequency and state, power limits, backup levels, charger start and stop, and alarms |

---

<div align="center">

[Install](../README.md#install) · [Full guide](USAGE.md) · [Join the test](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/discussions/38) · [Report a problem](https://github.com/TypQxQ/Sigenergy-Local-Modbus-mySigen/issues)

</div>
