# Student Job Finder

A free search for internships, co-ops and entry-level jobs in the U.S., for every college major.

**Open the site: https://jonasagront.github.io/aero-job-finder/**

- Search by title, company, major, city and distance, term, pay, date posted and work setting
- Only jobs posted in the past 7 days, so listings stay fresh (`MAX_AGE` in `jobfinder/board.py`)
- Every Apply button goes to the employer or its hiring system
- Save jobs and track applications in your own browser, with no account
- An RSS feed for each major, for job alerts
- Every search has its own address, so you can bookmark it or send it to a friend

## How it works

A GitHub Action (`.github/workflows/daily.yml`) runs `python run.py` about every 3 hours. It reads employer
career sites and a few public lists, then writes plain JSON files that the site loads. There is no server,
database or build step: `docs/` is the whole site.

| To change | Edit |
|---|---|
| Majors, and the words that match a job to them | `majors.toml` |
| Employers and lists for the public site | `board_sources.toml` (plus everything in `sources.toml`) |
| An employer's displayed name | `[employer_names]` in `board_sources.toml` |
| Which jobs count, places, pay, terms | `jobfinder/board.py` |
| The pages and their look | `docs/*.html`, `docs/assets/` |

Add an employer by finding one of its job links, copying the board id and adding a line to
`board_sources.toml`, or [open an issue](https://github.com/jonasagront/aero-job-finder/issues) with its name.

## Run it on your computer

```
python run.py                              # full scan (Python 3.12+, no packages to install)
python -m http.server 8772 --directory docs
python -m unittest discover tests
```

## Credits

Listings come from employers' public career pages, the
[Coawp U.S. internship list](https://github.com/coawp-com/US-Internships-2027) (CC BY 4.0, filtered and matched
to majors here) and the [Simplify](https://github.com/SimplifyJobs) internship and new grad lists. Not
affiliated with any employer listed.

The same scan also feeds an older, resume-scored page, described in [docs-ops/CLASSIC.md](docs-ops/CLASSIC.md).
