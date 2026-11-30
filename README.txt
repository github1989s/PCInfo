PC INFO - full hardware & software report
=========================================

1. Extract this zip (right-click > Extract All). Don't run it from inside the zip.
2. Double-click the file for your system:

   WINDOWS : Run-Windows.bat
             - Click "Yes" on the administrator prompt for full details.
             - If Windows shows "Windows protected your PC", click
               "More info" > "Run anyway".
             - If Python is already installed, it is used.
             - If not, the portable Python included in the "python" folder is
               used automatically. Nothing is installed on Windows and no
               internet is needed. Delete the folder to remove everything.

   MAC     : Run-Mac.command
             - First time: right-click > Open > Open (macOS blocks unsigned files).

   LINUX   : Run-Linux.sh   (or in a terminal: sudo bash Run-Linux.sh)

3. The report starts with summary sections at the top:
   - "System Health Check": hardware/software problems flagged in RED (disk full,
     failing disk, worn battery, overheating, firewall off, bad drivers, and more).
     Red = fix it, orange = worth a look, green = fine.
   - "Antivirus & Security": which antivirus is installed, whether it is on and up
     to date, Windows Defender status, firewall, past threats, and a security
     RATING out of 100 with a star score.
   - "Refurbished / Used Check": a verdict plus the clues behind it (disk power-on
     hours, battery cycles, Windows license vs. factory key, refurbisher branding,
     old user accounts, company management...). These are clues, not proof.
   - "Licenses, Product Keys & Serial Numbers": Windows key (installed, backup and
     the factory OEM key in the BIOS), Office licenses, other software keys found
     in the registry, and serial numbers of the PC, motherboard, RAM, disks, monitors.
   - "Saved Wi-Fi Networks & Passwords": every Wi-Fi network this PC remembers,
     with its real password (on Windows this needs the administrator "Yes").
   - Battery: design vs. current capacity, wear %, charge cycles, voltage, chemistry.
   - Storage shows the interface generation (NVMe PCIe Gen 3 / Gen 4 / Gen 5, or SATA).
   Keep the report private - it contains your product keys AND Wi-Fi passwords.

4. The report opens in your browser and is saved in this folder as
   PC-Report-<computer name>.html  (and .json).

Works on Windows 8.1 / 10 / 11 (64-bit, 32-bit, ARM), macOS 10.13+, and
most Linux distributions. No internet needed.

What's inside: pcinfo.py (the scanner), lib/ (prebuilt psutil for each OS),
python/ (official portable Python 3.12.8 for Windows 64-bit, 32-bit and ARM,
from python.org), and the three launchers.
