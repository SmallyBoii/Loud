Reelgain 3.1
============

Reelgain, formerly Loud, gives Spotify its own gain control on Windows.
A cassette deck shows the signal going in, the level coming out and how
much the limiter is holding back. Click the cassette for the last six
seconds of output. Other apps keep their own levels in shared mode.

Download and screenshots
-------------------------

    https://github.com/SmallyBoii/Loud/releases/latest

    Reelgain.exe             Portable Windows x64 app
    Reelgain-3.1.0.zip       Same app with documentation and license notices
    Docs/screenshots         Black cherry, Orchid and waveform screenshots

    The screenshots use fictional device names and generated meter data.
    The executable is unsigned. Compare Get-FileHash Reelgain.exe with
    Reelgain.exe.sha256 to check the file against the release.

First run
---------

    1. Use Windows 10 or 11 x64 with the Spotify desktop app, the Microsoft
       Edge WebView2 Runtime and two playback outputs. Keep the output you
       listen to as the Windows default.
    2. Choose a second output you cannot hear for Silent input. A muted
       display with a working audio endpoint or a separate virtual cable
       can serve this purpose. Keep that device available in Windows. If you
       need a virtual cable, see https://vb-audio.com/Cable/ for a separate
       product with its own license. Reelgain never picks this device for
       you: it waits until you choose one at the bottom of the deck or in
       Settings, and remembers it. If that device is unplugged, Reelgain
       says so and waits for it instead of switching to another one.
    3. Start with low listening volume and 0 dB gain. Open Reelgain.exe
       and choose Start. Check the device names along the bottom of the
       deck before increasing gain. An output used for loopback can also
       pick up other applications routed to that device.
    4. Drag the dial vertically or scroll to adjust gain in 0.5 dB steps
       from -24 to +24 dB. Double-click to reset. Ctrl+Alt+PageUp and
       Ctrl+Alt+PageDown adjust gain by 1 dB. Ctrl+Alt+0 resets it.
    5. Press Stop when finished. If Spotify has already closed, a hidden
       helper can wait for it to reopen and restore its previous route.

Upgrading from Loud
-------------------

    Stop and close Loud before launching Reelgain. Existing preferences,
    the startup entry name, the instance lock and the route recovery file
    retain the old Loud identifiers. If you used Start with Windows,
    turn it off in the old copy, then turn it on in Reelgain from its
    permanent location. The old executable is not removed automatically.

Controls and limits
-------------------

    Dense mode adjusts frequency bands independently. It can lift quiet
    passages. Increasing gain on an already loud track may produce little
    additional level. The sample limiter is not a true-peak guarantee.
    Lower the gain if you hear distortion.

    Max mode is the loudest. It does what Dense does, then trims peaks
    and keeps most of the damage where the music hides it. Start at +6 dB.
    More gain trims more, and above that the distortion grows faster than
    the loudness. Playback is about 50 ms later than in the other modes.
    Only one of Dense and Max is on at a time.

    Louder is harder on your ears. The WHO weekly limit is 40 hours at
    80 dB, 4 hours at 90 dB and 20 minutes at 100 dB. Turn the volume
    down if your ears ring or sound dull afterwards.

    Exclusive mode takes over the listening device. Other apps may go
    silent while it is active. Leave it off to share the output. Spotify
    must allow shared playback on the silent input.

    Choose one of nine finishes or follow Windows. Reel motion can follow
    Windows, run during playback or stay off.

    If routing fails, check Windows Volume mixer and the device selected
    for Spotify. Windows updates can affect the internal routing interface.
    The program does not change the default output.

Privacy
-------

    Audio is processed in memory. No telemetry, account or update service.
    Settings, a log and any outstanding route marker are in %APPDATA%\Loud.
    The optional startup entry uses the current user's Run key. To remove
    the app, turn off startup, stop playback processing and close the app.
    Allow any pending route restoration to finish before removing its files.

Build and test
--------------

    Use 64-bit Python 3.14 and the Visual Studio C++ x64 build tools with a
    Windows SDK. The internal Python package is still called loud.

    python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt
    .\tools\native.ps1 -Python .\.venv\Scripts\python.exe
    .\.venv\Scripts\python.exe -m unittest discover -s tests
    .\build.ps1
    .\tools\package.ps1 -Version 3.1.0

    The build writes ..\Reelgain.exe and runs its silent self-test.
    For a repeat package, select a fresh directory with -Out. The unit
    suite uses generated signals and fake devices. See Docs/CHANGELOG.txt
    for what was tested and Docs/ARCHITECTURE.txt for the signal path.

License
-------

    Smally Public License 1.0, a source-available license. Free to use,
    including at work. Modified releases require public source and a
    change record. Commercial offerings require substantial improvements.
    See LICENSE for the exact terms. Earlier MIT grants remain in effect.
    Third-party terms and the earlier MIT notice are in Licenses.

    Reelgain is independent of Spotify, Microsoft and VB-Audio.
