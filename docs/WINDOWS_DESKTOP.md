# QuantDesk on Windows (one click, no Docker)

This page is for someone who uses apps by clicking icons. You do not need Python, Docker, or the command line.

QuantDesk opens in its own window on your computer.

## What you need

- A Windows 10 or Windows 11 PC
- Internet for the first download of the installer
- About 5 minutes the first time

## Install

1. Download the installer.
   - Until the first GitHub Release exists, open the repository on GitHub, click **Actions**, open the latest **Windows desktop installer** run, and download the **QuantDesk-Setup-10.4.0** artifact. GitHub asks you to sign in, and the download is a ZIP file. Unzip it, then use **QuantDesk-Setup.exe** or **QuantDesk-Setup-10.4.0.exe**.
   - After a release tag such as `v10.4.1` is pushed, the GitHub Release page gives a direct **.exe** download. You do not need to unzip that file.
2. Double-click the file.
3. If Windows SmartScreen says the PC was protected, click **More info**, then **Run anyway**. The installer is not code-signed yet, so Windows shows this warning.
4. Click **Next**, then **Next**, then **Finish**. You do not need to allow administrator changes.
5. Leave **Open QuantDesk** ticked if you want the app to start immediately.

QuantDesk installs for your Windows user only, in:

`C:\Users\YOURNAME\AppData\Local\Programs\QuantDesk`

## Open QuantDesk

Double-click the **QuantDesk** icon on the desktop or in the Start menu.

The first open can take a minute while the app loads. Later opens are faster.

If QuantDesk is already running, the icon just opens the window again. It does not start a second copy.

## Stop QuantDesk

Closing the QuantDesk window does not stop the app. The app keeps running in the background so you can open it again quickly.

To stop it, open the Start menu and click **Stop QuantDesk**.

If nobody uses QuantDesk for 30 minutes, it also stops by itself.

## Where your data lives

Your downloads, saved strategies, Pine scripts, plots, logs, and saved Upstox keys stay outside the program folder, usually here:

`C:\Users\YOURNAME\Documents\QuantDesk`

Updating or uninstalling QuantDesk does **not** delete this folder unless you choose to delete your data.

If Documents cannot be used on your PC, QuantDesk stores the same files in:

`C:\Users\YOURNAME\AppData\Local\QuantDesk\data`

## Update

1. Stop QuantDesk.
2. Download the new **QuantDesk-Setup.exe**.
3. Double-click it and click Next until Finish.

Your Documents\QuantDesk folder and saved Upstox keys stay in place.

## Uninstall

1. Open Windows **Settings**.
2. Open **Apps**.
3. Find **QuantDesk** and choose **Uninstall**.
4. When asked whether to delete your data, choose **No** to keep downloads, strategies, and saved keys.

## Upstox login

The usual Upstox redirect URI is:

`http://localhost:8501`

QuantDesk prefers port 8501. If another program is already using 8501, QuantDesk uses the next free port and opens that address, for example `http://localhost:8502`. Upstox login expects `http://localhost:8501`. If you use Upstox login, close the other program so QuantDesk can use 8501.

## Troubleshooting

**SmartScreen blocked the installer.** Click **More info**, then **Run anyway**.

**The QuantDesk icon does nothing.** Wait one minute, then try again. If it still fails, open this log file and send it to the person who helps you with the computer:

`C:\Users\YOURNAME\AppData\Local\QuantDesk\runtime\launcher.log`

There is a second log next to it named `streamlit.log`.

**Windows says a port is in use.** Close the other program, or use the address QuantDesk opened. Then you can also click **Stop QuantDesk** and open QuantDesk again.

**The app window is blank.** Close it, click **Stop QuantDesk**, then open QuantDesk again.

**You want Docker instead.** See [QUICKSTART_BEGINNER.md](QUICKSTART_BEGINNER.md) and [DOCKER.md](DOCKER.md). The one-click installer on this page does not use Docker.
