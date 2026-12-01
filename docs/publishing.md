# Publishing Kinetic Lab to GitHub Pages

`.github/workflows/publish.yml` runs once a day (and on demand from the
Actions tab): it syncs new activities and publishes the static dashboard.

What gets published is only the exported page and its activity list: stats,
dates, distances, run splits and best efforts, and exercise history.
Activity titles are replaced with
generic labels because they often name places, and Strava activity ids are
left out because they link to pages that can show your route. Heart rate is
not published. GPS routes and coordinates are
dropped before anything is stored, and the database and Strava tokens never
leave the encrypted Actions cache.

One-time setup:

1. **Repository secrets** (Settings → Secrets and variables → Actions):
   - `STRAVA_CLIENT_ID` and `STRAVA_CLIENT_SECRET`: from your `.env`
   - `STRAVA_REFRESH_TOKEN`: run
     `python3 -c "import json; print(json.load(open('data/tokens.json'))['refresh_token'])"`
   - `DATA_KEY`: any long random string, e.g. the output of `openssl rand -base64 32`.
     It encrypts the cached database; keep it secret.
2. **Pages**: Settings → Pages → Build and deployment → Source: **GitHub Actions**.
3. Optional: a repository *variable* `STRAVADASH_WEEKLY_TARGET` for your
   weekly gym goal (default 3).
4. Merge to `main`, then Actions → **Publish Kinetic Lab** → **Run workflow**.
   The first run does a full sync and takes about an hour because of
   Strava's rate limits; later runs take a minute or two.

## Refreshing on demand

The **Refresh** button at the top of the published page runs the same
workflow right away, so new activities show up in 2 to 4 minutes instead of
waiting for the daily run. It shows each stage (syncing, building,
publishing) and says when the new page is live.

- Without setup, it opens the workflow on GitHub, where you press
  **Run workflow** (only you can), and the page waits for the new build.
- For one-click refresh, open *Set up one-click refresh* in the dialog and
  paste a **fine-grained token** limited to this repository with
  **Actions: Read and write** and nothing else. The token is stored only in
  that browser's local storage and is sent only to `api.github.com`; the
  published site never contains it. Anyone holding it could only run or
  cancel this repo's workflows (or clear its Actions cache, which costs one
  long re-sync), so set an expiry and use *Forget token* on shared devices.

Visitors see the button too, but without your token they cannot start a run.

GitHub pauses scheduled workflows on public repos after 60 days without a
commit; it emails you first and one click in the Actions tab re-enables it.
