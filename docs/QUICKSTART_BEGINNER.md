# QuantDesk in 5 minutes

This page is for someone who uses apps by clicking icons. You do not need to know programming, Docker, or the command line.

QuantDesk opens in your web browser, like a website that lives on your own computer.

## What you need

- A Windows 10/11 PC, or a Mac
- Internet for the first download
- About 10 minutes the first time (later opens are much faster)

## Windows: first-time setup

1. Download QuantDesk from GitHub (the green **Code** button, then **Download ZIP**) and unzip it.
2. Open the unzipped folder.
3. Double-click **Install-QuantDesk.bat**.
4. If Windows asks “Do you want to allow this app to make changes?”, choose **Yes**.
5. Follow the numbered steps in the window.
   - If Docker Desktop is missing, type **Y** to install it.
   - If the helper asks you to restart the computer, restart, then double-click **Install-QuantDesk.bat** again.
6. Wait while QuantDesk downloads. Leave the window open.
7. Your browser should open QuantDesk at `http://localhost:8501`.

You should now see desktop icons named **QuantDesk**, **Update QuantDesk**, **Stop QuantDesk**, **Backup QuantDesk**, and **Restore QuantDesk**.

Your saved work lives in:

`C:\Users\YOURNAME\QuantDesk\data`

If you used an earlier Docker install, setup copies that old saved work into this folder once. The old storage is kept and is not deleted.

## Mac: first-time setup

1. Download and unzip QuantDesk.
2. Double-click **Install-QuantDesk.command**.
3. If macOS says the file is from the internet, right-click it and choose **Open**.
4. Follow the numbered steps.
   - If Docker Desktop is missing, type **Y**.
   - If Homebrew is not installed, the helper opens the official Docker download. Install Docker, then run **Install-QuantDesk.command** again.
5. Wait for the download, then QuantDesk opens in your browser.

Your saved work lives in:

`/Users/YOURNAME/QuantDesk/data`

## Everyday use

| What you want | What to click |
|---|---|
| Open QuantDesk | Desktop icon **QuantDesk** |
| Stop QuantDesk | Desktop icon **Stop QuantDesk** |
| Get a newer QuantDesk | Desktop icon **Update QuantDesk** |
| Make a backup | Desktop icon **Backup QuantDesk** |
| Put a backup back | Desktop icon **Restore QuantDesk** |

Opening QuantDesk starts it if needed and opens the browser. Stopping QuantDesk does **not** delete your data.

## Enter Upstox keys

You can look around QuantDesk without keys. You need keys to download market data from Upstox.

1. Open QuantDesk.
2. On the left sidebar, choose **Upstox**.
3. Paste your **Upstox API Key**.
4. Paste your **Upstox API Secret**.
5. Leave Redirect URI as `http://localhost:8501` unless the page address uses a different number.
6. Click **Save to .env**.
7. Click **Open Upstox Login**, sign in, then paste the code from the address bar and click **Login (Upstox)**.

Keep those keys private. Do not email them or put them in a chat.

## Backups

**Backup QuantDesk** stops the app first, then writes a zip file into your Documents folder, named like `QuantDesk-backup-20261230-1530.zip`. The zip includes hidden settings files such as saved keys.

To restore:

1. Click **Stop QuantDesk**.
2. Click **Restore QuantDesk**.
3. Choose the zip file.
4. Confirm.
5. Click **QuantDesk** to open the app again.

Restore keeps a copy of the previous data folder next to the new one, in case you need it.

## If something goes wrong

| What you see | What to do |
|---|---|
| Docker is not installed | Run the installer again and type **Y**, or install Docker Desktop from [docker.com](https://www.docker.com/products/docker-desktop/). |
| Docker does not start | Open **Docker Desktop** yourself, wait until it looks idle, then click **QuantDesk**. |
| Virtualization is disabled | Restart, enter BIOS/UEFI, turn on Intel VT-x or AMD-V / SVM, save, then try again. Ask for help if you do not see those words. |
| Windows asks to update WSL | Accept the WSL update, restart if asked, then run the installer again. |
| The page does not load | Wait one minute. Click **QuantDesk** again. If it still fails, restart the computer. |
| Port 8501 is busy | The installer picks another number such as 8502. Use the address it prints, for example `http://localhost:8502`. |
| Antivirus or SmartScreen warning | Choose **More info** then **Run anyway**, or **Allow**, if you downloaded QuantDesk from the official GitHub page. |
| “QuantDesk is not installed yet” | Double-click **Install-QuantDesk.bat** (Windows) or **Install-QuantDesk.command** (Mac). |
| Update failed | Check the internet, open Docker Desktop, then click **Update QuantDesk** again. |

Log files:

- Windows: `C:\Users\YOURNAME\QuantDesk\logs`
- Mac: `/Users/YOURNAME/QuantDesk/logs`

## Cloud / VPS (optional)

Running QuantDesk on a rented internet server is a one-time job for someone technical. They should follow [docs/DOCKER.md](DOCKER.md), turn on the login password, and never leave the app open to the public without that password.

## For technical users

Image build, Compose files, HTTPS, and backups of the named Docker volume are in [docs/DOCKER.md](DOCKER.md).
