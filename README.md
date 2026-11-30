# PCInfo — full PC hardware & software report

A single-file, cross-platform tool (Windows, macOS, Linux) that scans a PC and
produces a detailed, printable report of its hardware and software. Just extract
and double-click — no installation needed.

## How to run

1. Download the repo (**Code → Download ZIP**) or a packaged release, and extract it.
2. Double-click the launcher for your system:
   - **Windows:** `Run-Windows.bat` — click **Yes** on the administrator prompt for full details.
   - **macOS:** `Run-Mac.command` — first time, right-click → **Open** → **Open**.
   - **Linux:** `Run-Linux.sh` — or `sudo bash Run-Linux.sh` for serials and disk health.

The report opens in your browser and is saved next to the launcher as
`PC-Report-<computer name>.html` (and `.json`). Use the **Print / Save as PDF**
button in the report for a clean A4 portrait printout.

> On Windows, a private copy of Python is bundled in `python/`, so it runs even
> if Python isn't installed — nothing is installed system-wide.

## What it reports

- **System Health Check** — problems flagged in **red**: full/failing disk, worn
  battery, overheating, firewall off, bad drivers, pending restart, and more.
- **Antivirus & Security** — installed antivirus, whether it's on and up to date,
  Windows Defender status, firewall, past threats, and a **security rating /100**.
- **System & OS** — edition, build, install date, manufacturer, model, uptime.
- **CPU** — model, cores/threads, clocks, caches, instruction sets, live usage.
- **Memory** — totals plus each RAM stick (size, type, speed, part no., serial).
- **Motherboard / BIOS** — board, BIOS, UEFI/Secure Boot, TPM.
- **GPU & monitors** — model, VRAM, driver, resolution; monitor models.
- **Storage** — each disk's model, type, health, serial, and **interface
  generation** (NVMe PCIe Gen 3 / 4 / 5, or SATA).
- **Network** — adapters, IP/MAC, DNS, gateway, data sent/received.
- **Saved Wi-Fi networks** — every remembered network and its password.
- **Battery** — design vs. current capacity, wear %, charge cycles, voltage, chemistry.
- **Licenses & keys** — Windows key (installed / backup / factory OEM), Office,
  other software keys, and hardware serial numbers.
- **Refurbished / Used check** — clues such as disk power-on hours, battery cycles,
  a mismatched Windows license, and refurbisher branding.
- **Software** — runtimes, top processes, startup items, services, and every
  installed application.

## Command line

```bash
python pcinfo.py --html report.html --json report.json --open
python pcinfo.py --no-software          # skip the slow installed-apps scan
python pcinfo.py --section cpu --section gpu
```

## Privacy

The generated report contains **product keys and Wi-Fi passwords**. Keep it
private. Reports are excluded from git by `.gitignore` and are never committed.

## Notes

- Some details (RAM module info, serials, disk SMART) need Administrator / root.
- `psutil` is bundled per-OS in `lib/`; the tool also works without it, with fewer details.
- The bundled Windows Python is the official build from python.org (PSF license);
  `psutil` is BSD-licensed.
