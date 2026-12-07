# Friend edition: instructions (paste to a contributor)

Hi! I'm collecting internet quality data for my final-year project (smart link selection for SD-WAN). I need a few hours of your connection's ping + speed data each evening. It sends nothing anywhere; you just zip a folder and send it to me.

What it does: 1 ping per second to 1.1.1.1 and a 10 MB download and 5 MB upload test every 5 minutes (about 1.1 GB over 6 hours). Runs only 6pm to midnight. It stores your first name, ISP, city and the labels you type, nothing else (no IP address saved).

Setup (one time):
1. Install Python 3 from python.org if you don't have it (tick "Add to PATH" on Windows).
2. Save the file friend_collector.py I sent you anywhere.
3. Open a terminal / Command Prompt in that folder and run:
   python friend_collector.py
   (Mac/Linux: python3 friend_collector.py)
4. Answer the 6 questions once. Leave the window open; keep the PC awake and plugged in. Wired is best.

Daily: run the same command around 6pm. It stops itself at midnight and waits for tomorrow if left open.
Don't run heavy downloads/streaming on that PC during the window if you can avoid it.
After a few days: zip the folder "sdwan_capture" in your home directory and send it to me. Say stop anytime and I'll delete your data.

## Windows one-click (recommended)
Unzip friend_pack.zip, double-click install_windows.bat. Answer the 6 questions once. Done: it starts itself daily at 6pm (or at login between 6pm and midnight), runs hidden, stops at midnight. To remove: double-click uninstall_windows.bat. Mac/Linux: run python3 friend_collector.py each evening.
