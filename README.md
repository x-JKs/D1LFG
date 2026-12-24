<p align="center">
  <img src="assets/logo.png" alt="Destiny emblem" width="144">
</p>

<h1 align="center">D1 LFG</h1>

<p align="center">A desktop view of live Destiny 1 Looking for Group posts on Xbox.</p>

<p align="center">
  <a href="https://github.com/x-JKs/D1LFG/releases/latest"><strong>Download the latest portable release</strong></a>
</p>

## What it does

- Shows Xbox One Destiny 1 LFG posts and refreshes them every 30 seconds without clearing the list.
- Lets you search posts, open details, see confirmed fireteam members, and mark yourself interested.
- Highlights Xbox friends and players on your personal avoid list.
- Shows new post notifications for every post or only descriptions matching your keywords. You choose the monitor and corner.
- Shows Destiny 1 raid clear counts for the host and confirmed players when you open a post, if you add your own Bungie API key.
- Includes optional seasonal themes, with a manual theme choice and an automatic date based mode.

## Get started

1. Download the Windows portable ZIP from [Releases](https://github.com/x-JKs/D1LFG/releases).
2. Extract the entire ZIP. Keep the EXE and `settings` folder together.
3. Run `DestinyXboxLFG-Portable.exe` and sign in with your own Microsoft account when prompted.
4. If you want raid clear counts, add your own Bungie API key in Settings.

The portable app keeps its settings, encrypted sign in, and web cache beside the EXE in `settings`. The release ZIP starts with an empty `settings` folder. **Do not share your personal `settings` folder after signing in.**

The app needs Windows and the Microsoft Edge WebView2 Runtime. Notifications appear while the app is open. Raid stats load only when you open a post.

## Build from source

Install Python 3.11, then run:

```powershell
py -3.11 -m pip install -r requirements.txt
py -3.11 desktop.py
```

To build and publish the portable EXE, run `Create-Release.bat`. It pushes any changed app files, picks the next version automatically, checks release access before building, packages the EXE with an empty `settings` folder, and uploads the ZIP to GitHub. If an upload fails, run it again to resume the draft release without rebuilding the ZIP.

## Updating this repository

Double click `Update-GitHub.bat` to push a code change without making a release. Double click `Create-Release.bat` to enter your GitHub key first, then one note about what changed. It uses that note for the commit if needed and advances the release version automatically (`v1.0.0`, then `v1.0.1`, and so on). Use a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new) with **Repository access: Only select repositories → D1LFG** and **Contents: Read and write**. This is a GitHub token, not a Bungie API key. It is requested in the terminal and is not saved in this repository.

The scripts only stage the app source, logo, README, and publishing scripts. Build output and personal settings are ignored.

## About

D1 LFG is an independent community app. It uses an undocumented Xbox LFG service that Microsoft may change. It is not affiliated with Microsoft, Xbox, Bungie, or Destiny.
