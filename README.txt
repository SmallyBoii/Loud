Loud
====

Why is Spotify still too quiet, with every volume slider already at 100 %?

Windows stops at 100 %. Loud boosts Spotify by up to +24 dB past that, keeps it from clipping, and plays it on
your speakers or headphones next to everything else. Games, Discord and your browser keep their own volume,
because only Spotify goes through Loud.


What you get
------------

    Loud.exe          the whole app, one file (about 25 MB), nothing to install
    Loud-2.0.0.zip    the same Loud.exe plus this README, the license, the third-party licenses and the docs

Each download has a .sha256 file next to it, so you can check that you got the file that was published:

    Get-FileHash Loud.exe

and compare the hash with the one in Loud.exe.sha256.


Run it
------

You need Windows 10 or 11 (64-bit), Spotify for Windows, the Microsoft Edge WebView2 Runtime (already part of
Windows 11 and of up-to-date Windows 10) and a second sound output (see "The silent detour" below).

  1. Double-click Loud.exe. Put it anywhere you like.
  2. Press Start. Loud sends Spotify to the silent detour by itself, boosts it, and plays it on your speakers.
  3. Press Stop, or close the window, and Spotify goes back to where it was.

Windows SmartScreen may say "Windows protected your PC" the first time, because Loud.exe is not code-signed
(a certificate costs money). Click More info, then Run anyway. The source is in this repository and the release
files are built by the workflow in .github\workflows, so you can check what you run or build it yourself.

To remove Loud: close it, untick "Start with Windows" if you ticked it, delete Loud.exe and delete the folder
%APPDATA%\Loud. Nothing else is left behind.


The window
----------

    Docs\screenshots\loud.png

The top line says what Loud is doing (off, waiting for Spotify, boosting, reconnecting) and where Spotify is
sent. Under it, a live picture of the last 6 seconds: blue is the boosted sound, orange caps mark where the
limiter held it down at the ceiling. Below that are the boost slider (-24 to +24 dB), where you hear it, which
device Spotify detours through, and where Spotify goes back to afterwards. On the right are three switches:
Dense mode, Bypass Windows effects and Start with Windows.

The window follows the Windows light or dark setting, and remembers its size and place.


What it does
------------

Boost.
    -24 to +24 dB in 0.5 dB steps (+6 dB is about twice as loud, +12 dB about four times). It fades in over
    1.5 seconds every time Loud starts, so nothing jumps to full level. Hotkeys work from any window:
    Ctrl+Alt+PageUp and Ctrl+Alt+PageDown change it by 1 dB, Ctrl+Alt+0 sets it back to 0 dB.

Limiter.
    A look-ahead peak limiter holds the sound at -0.3 dBFS, so extra boost does not turn into crackling.

Dense mode (off by default).
    A clean limiter stops getting louder once the peaks reach the ceiling. Dense mode raises the average level
    instead: it splits the sound into three bands (below 200 Hz, 200 Hz to 2.5 kHz, above 2.5 kHz), compresses
    each band slowly on its own and adds a gentle lift around 3 kHz, where hearing is most sensitive. It does
    not bend the waveform the way clipping does. Measured on generated test signals (not on real songs): about
    4 dB louder than clean on a loud master at 0 dB boost, 4 to 8 dB louder on quieter material, under 0.2 %
    distortion. On a song that is already loud at +12 dB it adds almost nothing; that is as far as a clean
    process can go. Switching it on or off crossfades, so it never clicks.

Automatic routing.
    Loud sends Spotify to the silent detour when you press Start and puts it back when you press Stop or close
    Loud. Windows remembers an app's output even after it is closed, so if Spotify was closed first, or Loud
    crashed, a small hidden copy of Loud (Loud.exe --restore-route) waits for Spotify to start and puts it back
    then. It quits as soon as that is done or Loud is opened again.

Following your devices.
    If you change the Windows default output, Loud follows it. If a device is unplugged, Loud keeps trying to
    reconnect every 2 seconds instead of stopping.

Bypass Windows effects (off by default).
    Plays through your speakers in WASAPI exclusive mode, which skips Windows and driver effects such as
    loudness equalization or Equalizer APO. It takes the device over, so every other app is silent on it while
    Loud runs. The switch says so.

Start with Windows (off by default).
    One value in your own Run key (HKCU\Software\Microsoft\Windows\CurrentVersion\Run). Untick it to remove it.
    If Loud was boosting when you closed it, it starts boosting again when opened.


The silent detour
-----------------

Windows can send each app to a different output, but it cannot make one app louder than 100 %. So Loud sends
Spotify to a second output you do not listen on, hears it there with WASAPI loopback, boosts it and plays it on
your real speakers:

    Spotify  ->  silent second output  ->  Loud: boost, Dense mode, limiter  ->  your speakers
    other apps  ------------------------------------------------------------>  your speakers

  - Two outputs (for example speakers plus a monitor with built-in sound): nothing to set up. Loud uses the one
    that is not your Windows default.
  - One output (most laptops): install the free VB-Cable from https://vb-audio.com/Cable/ (a virtual audio
    device by VB-Audio, a separate download under its own terms, not part of Loud), restart, and keep your real
    speakers as the Windows default. Loud has a button that opens that page.

Your Windows default output is never changed.

Why not without a second output? Loud could hear Spotify on its own (process loopback), but Spotify would then
also play unboosted on your speakers. Muting it in the mixer also silences what Loud hears; this was tested.


Tips
----

  - In Spotify, Settings > Audio quality: turn audio normalization off, or set the volume level to Loud.
  - Leave Spotify's own Exclusive Mode off. It blocks Loud from hearing Spotify.
  - Keep the Windows volume of your speakers at 100 %. Loud shows a fix if it is lower.
  - If the orange caps cover most of the picture, more boost will not make it louder. Try Dense mode.
  - Very loud sound can damage your hearing and your speakers. Raise the boost slowly.


Privacy
-------

  - No telemetry, no accounts, no update checks, no analytics. Loud has no network code and never uploads
    anything. The only thing it can open on the internet is the VB-Cable page in your browser, when you press
    that button.
  - The window is a local page shown by WebView2 in private mode; it loads nothing from the internet.
  - It stores three small files in %APPDATA%\Loud: settings.json, route.json (only while Spotify's original
    output is still owed back to it) and loud.log. The audio is processed in memory and never written to disk.


Settings
--------

Everything is in the window. The file behind it is %APPDATA%\Loud\settings.json:

    source       the Windows id of the silent detour device
    gain_db      the boost
    dense        Dense mode on or off
    exclusive    Bypass Windows effects on or off
    autostart    start boosting when opened (true if Loud was boosting when it was closed)
    window       the window's last position and size

Delete the folder to reset everything.


Build from source
-----------------

You need Python 3.12 or newer on Windows.

    python -m venv .venv
    .venv\Scripts\pip install -r requirements.txt
    .venv\Scripts\python -m loud                          run from source
    .venv\Scripts\python -m unittest discover -s tests    the tests
    .venv\Scripts\python -m loud.probe                    list playback devices and which apps use them; plays nothing
    .\build.ps1                                           builds Loud.exe (PyInstaller) into ..\Loud
    .\tools\package.ps1 -Version 2.0.0                    builds release\ with the exe, the zip and their .sha256 files

Testing. The tests need no audio hardware and never touch Spotify or your devices. The gain stage, the limiter
and Dense mode are tested on generated signals (they must add back up exactly, stay under the ceiling, stay
under 0.5 % distortion on a loud sine and actually be louder). The real-time loop runs against simulated devices.
The window's logic (states, reconnecting, following the default output, closing) runs against fakes, and so does
the routing keeper (engage, release, the owed restore after Spotify was closed). Checked only by hand: real
Spotify audio on real speakers, with a monitor as the detour, and the routing being put back on Stop and on
close. Not yet tried by hand: VB-Cable as the detour on this version, unplugging a device while boosting, and the
hidden restore helper in real use.

Code layout: loud\wasapi.py (devices, loopback capture, output), loud\engine.py (real-time loop), loud\dsp.py
(gain, limiter), loud\dense.py (Dense mode), loud\routing.py and loud\routekeeper.py (sending Spotify and
putting it back), loud\helper.py (the hidden restore helper), loud\controller.py (app logic, no UI),
loud\webapp.py and loud\ui\index.html (the window). More in Docs\ARCHITECTURE.txt and Docs\DECISIONS.txt.


Limits
------

  - Windows 10 or 11, 64-bit only, and it needs a second output (or VB-Cable).
  - Automatic routing uses an internal Windows interface (the one the Volume mixer uses). It is not a public
    API and a future Windows update could change it. If it stops working, the top line shows that Spotify is not
    going to the detour (the error is in loud.log), and you can still set Spotify's output by hand in
    Settings > System > Sound > Volume mixer.
  - The clean limiter cannot go past your speakers' maximum level. Dense mode gets more, but not on songs that
    are already very loud at high boost.
  - About 36 ms of delay (8 ms of it is Dense mode, which always runs so the delay never changes). Fine for
    music, not for lip-syncing video.
  - Bypass Windows effects makes every other app silent on your speakers while Loud runs.
  - Loud.exe is a PyInstaller bundle and can take a few seconds to open. Some antivirus programs distrust
    unsigned PyInstaller programs; the checksum and the source are there so you can check.


For the security-minded
-----------------------

Loud runs as your normal user and never asks for administrator rights. It writes only to %APPDATA%\Loud and,
if you tick Start with Windows, one value in your own Run key. It starts one other program: itself, hidden, with
--restore-route, as an argument list (no shell). The window's page can only call the functions Loud exposes to it
(start, stop, boost, the switches, choosing the detour device); the VB-Cable button opens a fixed address, never
one from the page. The release workflow has a read-only token, pins every action to a full commit hash, runs the
tests before packaging, and only its last job can publish, uploading what the build job made. See
Docs\SECURITY.txt to report a problem.


License
-------

MIT (LICENSE). Bundled libraries and their licenses: Licenses\THIRD-PARTY-NOTICES.txt. What changed in each
version: Docs\CHANGELOG.txt.

Spotify is a trademark of its owner. Loud is an independent project, not affiliated with or endorsed by Spotify
or VB-Audio.
