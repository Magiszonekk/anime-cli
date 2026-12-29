# Privacy policy

anime-cli runs on your computer. It has no server of its own, it collects no statistics, and whoever
makes it learns nothing about you or about what you watch.

By installing anime-cli, or by logging in with it, you agree to what is said here.

## What it keeps on your computer

On Linux, unless you have set `XDG_DATA_HOME` or `XDG_CONFIG_HOME`:

| File | What is in it |
| --- | --- |
| `~/.local/share/anime-cli/history.db` | the titles and episodes you have played, how far you got and when, and what MyAnimeList has not been told yet |
| `~/.local/share/anime-cli/mal-token.json` | your login to MyAnimeList: tokens, never your password |
| `~/.local/share/anime-cli/mal-account.json` | the name of the account that logged in last, and since when |
| `~/.config/anime-cli/mal-client-id` | your Client ID |
| `~/.config/anime-cli/tui.json` | the theme and the highest quality you have chosen |

Only your user can read the last four. The history has the permissions that your files usually have.
Empty `.lock` files can lie beside the login.

Your MyAnimeList list, descriptions and covers are only kept in memory, until you quit.

## What it sends, and to whom

**MyAnimeList**, once you have entered a Client ID. Every request carries the Client ID or your
login, and shows which seasons and titles you look at. While you are logged in, the program also
reads your user name and your list. When you finish an episode, it sends how many episodes of the
title you have watched and its state on your list, like "watching". After your first login that
includes what you finished here before. Covers come from the picture server of MyAnimeList, without
your Client ID and your login. What happens to the data there is said in
[their privacy policy](https://myanimelist.net/about/privacy_policy).

**The site of your video source**, if you have installed an add-on: what you search for, which titles
and episodes you open and, when you look for new episodes, which airing shows you are watching.
Videos and subtitles come from the hosts that this site names. The README of the add-on says which
site it is.

Like everybody you connect to, they also see your IP address. The program contacts nobody else.

## How to get rid of it

- `anime logout`, or the window that opens with `a`, deletes the login from your computer.
  MyAnimeList is not told about it, there the login runs out by itself within a month.
- To delete everything, remove `~/.local/share/anime-cli` and `~/.config/anime-cli`. Uninstalling the
  program leaves both.
- What is on your MyAnimeList list stays there. You can change or delete it on their website.

## Questions and problems

Write to <https://github.com/Magiszonekk/anime-cli/issues>, also when somebody misuses the program.
That page is public, so leave out your Client ID and your login.

All changes of this policy are in
[its history](https://github.com/Magiszonekk/anime-cli/commits/main/PRIVACY.md).
