# ScreenInfo

Cast to, control and run signage on smart TVs of any brand from one web page on your PC.

## Start

1. Double-click **start.bat**. The first start installs what it needs (Python 3.11 or newer must be present).
2. Create a password when the page opens. This can only be done on the PC itself.
3. Run **allow-firewall.bat** once, so TVs and phones can reach the PC on port 8770. If another product runs the firewall, such as ESET, allow incoming TCP 8770 there.
4. Choose **Find TVs**, add each one, and approve the connection on the TV.

Keep the black window open while you use it. From a phone, open the address shown under Settings.
To start it with Windows, press Win+R, enter `shell:startup`, and put a shortcut to start.bat in that folder.

## What works on which TV

| | Samsung TV (2016+) | LG webOS | Android / Google TV | Fire TV | Roku | Chromecast | Other DLNA TV |
|---|---|---|---|---|---|---|---|
| Pictures and video | Yes | Yes | Yes | With VLC | With Media Assistant | Yes | Yes |
| Remote buttons | Yes | Yes | Yes | With debugging | Yes | No | No |
| Volume level | Yes | Yes | Yes | Up/down | Up/down | Yes | Yes |
| Turn off | Yes | Yes | Yes | With debugging | Yes | No | No |
| Open apps, switch input | Yes | Yes | Yes | With debugging | Yes | No | No |
| Live picture of the screen | No | Yes | With debugging | With debugging | No | No | No |
| Signage in its browser | Yes | Yes | If it has one | Yes, with debugging | No, use "Sent from this PC" | No, use "Sent from this PC" | Open the page by hand |

Any screen with a web browser can show signage: choose **Add a screen by hand** and open its address on the screen.

**Live picture.** LG shares a small still about once a second. Android needs debugging turned on. Samsung and Roku do not
offer it, so ScreenInfo shows the app in use and whatever it sent. Protected video (Netflix and similar) usually shows black.

## Samsung commercial displays (QMC, QBC, QHC, QMR and similar)

These are not home TVs: they ignore the usual "open the browser" command and have their own control port, TCP 1515.

1. Open the display in ScreenInfo, go to **Details**, and connect **Samsung display control**. If Secured Protocol is on, enter the display's PIN.
2. Store the ScreenInfo page as the display's browser home page, once. For one display or many, use **Set up Samsung displays** at the
   top of the TVs page: you steer one display from the dashboard, ScreenInfo types the address, then repeats the same presses on the others.
   By hand it is Menu > Features > Web Browser > Settings > Home Page: *Custom*.
3. Press **Take over screen**. From then on, casting and signage take over by themselves.

The address is the same for every display, `http://<this PC>:8770/tv`, because ScreenInfo recognises each one by its IP address. Give the
displays fixed addresses (a DHCP reservation is enough). Displays behind NAT need their own address from the **Signage** tab instead.
Because the address is shared, Samsung's own Settings > Clone Product (USB) may also carry it between displays of the same model and firmware.

**Give the screen back** returns to the source that was showing before. ScreenInfo does not touch URL Launcher, Custom App or MagicInfo,
so a signage player already set up there stays as it is. Keep the PC on a fixed IP address, because the display stores it.

## Settings to change on the TV

- **Turn on from the PC:** Samsung: Settings > General > Network > Expert Settings > *Power On with Mobile*.
  LG: Settings > Support or General > *TV On With Mobile* or *Wake on LAN*. Android: enable network standby. Menu names vary by year.
  A wired connection is the most reliable. Waking a TV on another subnet needs the router to pass directed broadcasts.
- **Samsung keeps asking or refuses:** Settings > General > External Device Manager > Device Connection Manager >
  Access Notification: *First Time Only*. Remove ScreenInfo from the Device List if it was denied.
- **Roku ignores buttons:** Settings > System > Advanced system settings > Control by mobile apps > Network access: *Enabled*.
  To show media, add the free *Media Assistant* channel. It is made by a third party.
- **Android and Fire TV debugging:** Settings > System > About, press OK on the build number seven times, then turn on
  USB or network debugging in Developer options. TVs that offer only *Wireless debugging* with a pairing code are not supported.
- **Signage:** turn off the TV's screen saver, auto power off and energy saving. Press OK once on the remote for full screen.

## Several sites

Each TV can have a location, and whole locations can be selected or scheduled. The network search only covers the PC's own
subnet. For others enter a range such as `192.168.20.0/24`. The PC must be able to route to the TVs, and the TVs must be able
to route back to the PC on TCP 8770, because they fetch the files from it.

Ports the PC uses to reach TVs: 8001, 8002 (Samsung), 1515 (Samsung commercial displays), 3000, 3001 (LG), 8008, 8009 (Cast), 8060 (Roku), 6466, 6467 (Android
remote), 5555 (debugging), UDP 1900 and 5353 (search), UDP 9 (wake). DLNA ports differ by brand.

## Security

- The dashboard needs the password. It uses plain HTTP, so keep it on trusted networks and never forward port 8770 from the internet.
- Media links and TV pages work without signing in, because TVs cannot sign in. Media links are long and random, and each TV's page has a short code. Do not put confidential files in the library.
- `data` holds your media and the keys to your TVs. Back it up, and do not share it.
- Debugging gives full control of an Android TV. Turn it on only on networks you trust.
- Keep TV firmware up to date.
- Forgotten password: `start.bat --reset-password`, then start again.

## For developers

`screeninfo/drivers` has one file per protocol. `manager.py` chooses between them and runs signage. `tests` runs the real
server against pretend TVs (Linux): `pip install pytest`, then `pytest -q tests`.
