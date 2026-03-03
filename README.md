# CU Boulder Class Capture Downloader

Bulk-download recorded lectures from CU Boulder's Mediasite class capture system.

## How CU Boulder Stores Lecture Recordings

CU Boulder uses [Sonic Foundry Mediasite](https://www.mediasite.com/) to host class recordings at `cu-classcapture.colorado.edu`. The system works like this:

1. **Channels** — Each course has a Channel page (e.g., `/Mediasite/Channel/<id>/...`) that lists all recorded lectures. Channels are paginated, typically showing ~12 lectures per page.

2. **Presentations** — Each lecture is a "Presentation" identified by a 32+ character hex GUID. These IDs are embedded in the page HTML but aren't exposed as simple links — the channel page loads them dynamically via JavaScript.

3. **HLS Streaming** — When you click play on a lecture, the Mediasite player fetches an HLS manifest (`.m3u8`) from their CDN. The actual video is streamed as hundreds of small fragments, not served as a single downloadable file.

4. **SSO Authentication** — Everything is behind CU Boulder's federated SSO (`fedauth.colorado.edu`), requiring IdentiKey credentials to access.

## How This Script Works

1. **Authenticates** via CU Boulder SSO using Playwright (headless browser automation). Saves the session so you only need to log in once.

2. **Paginates** through all pages of the channel, scanning the HTML for presentation GUIDs on each page.

3. **Opens all lectures in parallel** — launches every lecture in its own browser tab simultaneously.

4. **Clicks play** on each tab and intercepts the network request to capture the HLS manifest URL.

5. **Downloads** each lecture using `yt-dlp`, which handles reassembling the HLS fragments into a single video file.

## Setup

### Prerequisites

- Python 3.10+
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) installed and on your PATH

### Installation

```bash
git clone https://github.com/Yash1hi/CU-Boulder-Class-Downloader.git
cd CU-Boulder-Class-Downloader

python3 -m venv venv
source venv/bin/activate

pip install -r requirements.txt
playwright install chromium
```

### Configuration

Copy the example env file and fill in your IdentiKey credentials:

```bash
cp .env.example .env
```

Edit `.env`:
```
CU_USER=your_identikey
CU_PASS=your_password
```

## Usage

```bash
python3 download-lectures.py <channel_url> [options]
```

### Examples

Download all lectures from a course channel:
```bash
python3 download-lectures.py "https://cu-classcapture.colorado.edu/Mediasite/Channel/<channel_id>/browse/null/most-recent/null/0/null" --headed
```

Only capture manifest URLs without downloading (useful for testing):
```bash
python3 download-lectures.py "<channel_url>" --headed --skip-download
```

Save to a specific directory:
```bash
python3 download-lectures.py "<channel_url>" --headed -o "CSCI-2400-lectures"
```

### Options

| Flag | Description |
|------|-------------|
| `--headed` | Run browser visibly (required for Duo MFA) |
| `--output`, `-o` | Output directory (default: `downloads/`) |
| `--skip-download` | Only capture manifests, skip yt-dlp download |
| `--timeout` | Seconds to wait for manifest capture (default: 30) |

### Notes

- Use `--headed` on first run so you can complete Duo two-factor authentication if prompted.
- Session cookies are saved to `.session/` and reused on subsequent runs, so you won't need to log in every time.
- Manifest URLs are saved to `manifests.txt` so you can re-download without re-scraping.
- Videos are saved as `lecture_001.mp4`, `lecture_002.mp4`, etc.

## Disclaimer

This tool is intended for personal use by enrolled CU Boulder students to download their own course recordings for offline study. Respect your university's acceptable use policies.
