"""
YouTube API Script to fetch videos and shorts from BJJ channels
Requires: google-api-python-client
Install with: pip install google-api-python-client

By default only videos that are not already in the JSON files are fetched.
Run with --full to re-fetch everything (refreshes view counts, titles, etc.).
"""

import argparse
import json
import sys
import re
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import os

# Read API key from environment variable (for CI/CD) or use hardcoded value (for local dev)
API_KEY = os.environ.get('YOUTUBE_API_KEY')

# List of BJJ channels to scrape
BJJ_CHANNELS = ["@JonThomasBJJ","@ArnaudPiétéUnidade",
    "@TarikBJJ"
    , "@JordanTeachesJiujitsu", "@DefensiveBJJ", "@LachlanGilesBJJ", "@KeenanCornelius", "@WrestlingUniversity", "@LIMIBJJ", "@jjbcanape", "@josephbreza-grappling9459", "@shintaronakano2842", "@FrenchGuianajiu-jitsuTV",
    "@InvisibleJiuJitsu", "@kurtosiander", "@Chewjitsu", "@BJJFanatics", "@BJJScout", "@LEONLARMAN", "@DubiousDom", "@Heather_MorganBJJ",
    "@GracieBreakdown", "@BJJLibrary", "@BernardoFariaBJJ", "@MMALeech", "@ZombieProofBJJ", "jonathan_bjj", "@BJJHEAVY-t8h", "Phenix_technique",
    "@Wardziak", "@EnergiaMartialArts", "@vincenguyenbjj", "@Grapplers_Guide", "@atosjiujitsuhq", "@bzglick", "@Shigashi84",
    "@BTeamJiuJitsu", "@BJJGlobetrotters", "@JiuJitsuInMinutesbyJasonScully", "@SticksandStonesBJJ",
    "@nathanorchard10p",  "@YoshiJiuJitsuTech", "@zukaBJJ", "@yogaforbjj", "@darkhorsemartialarts","@roydean", "@1MinuteJiuJitsu","@samir.bensaid", "@ArtofJiuJitsu", "@mendesbros", "@Submissions101", "@DeepDiveJJ",
"@BJJTrickster", "@poundforpoundmunich", "@BirdWiltseBjj", "@10thplanetnetwork42", "@brandonmcninja", "@10thPlanetBathNY", "@twistereddie","@Gordonlovesjiujitsu", "@lutaonthemat", "@JiuJitsuFlo" ,  "@TeachMeGrappling",#, "UCBNsOFfO-TZDIpygfz5paa"
    # Technique and analysis
    "@StephanKesting", "@standardjiujitsu", "@ThinkAboutGrappling", "@GrapplingTheoryHQ",
    "@conceptualgrappling", "@TheAndrewWiltse", "@Keenanonline", "@fritzdagger", "@CobrinhaOnline",
    "@GracieAcademy", "@graciebarra", "@BJJHacksTV", "@bjjafter40", "@AyrshireGrappler",
    "@masonfowlerbjj", "@JFLOJUDO",
    # French-language
    "@unidadeacademy", "@QuentinBJJ69", "@metajjb", "@dannyplabjj", "@OnTheRoad-Bjj", "@NRFight",
    "@cfjjbofficiel1506", "@Kombarte", "@TheOnlyFlow", "@charitidisbjj"
]


# Cache of channel handle -> channel ID, so each handle is only looked up once. Delete an entry to have it looked up again.
CHANNEL_IDS_FILE = 'channel_ids.json'


# Descriptions are cut to this length to keep the files the web app downloads small
MAX_DESCRIPTION_CHARS = 300


# Example list of 'fight & match' channels (events, match highlights)
# You can add or remove channels here (use the channel handle or name)
FIGHT_CHANNELS = [
    "@Flograppling", "@ArtofJiuJitsu","@BTeamJiuJitsu", "@adcc-official",
    "@IBJJF", "@polarisbjj", "@ufcbjjofficial", "@QUINTET-fight",
    # "@FloGrapplingHighlights",
    # "@UFC"  # optional — replace with whatever fight/match channels you want
]


def get_youtube_service():
    """Initialize YouTube API service"""
    try:
        service = build('youtube', 'v3', developerKey=API_KEY)
        return service
    except Exception as e:
        print(f"Error creating YouTube service: {e}")
        print("Please check your internet connection and API key.")
        raise


def get_channel_id(youtube, channel_name):
    """Get channel ID from a handle or name. Returns None if there is no such channel."""
    # An exact handle lookup costs 1 quota unit; the name search below costs 100
    response = youtube.channels().list(part='id', forHandle=channel_name).execute()
    if response.get('items'):
        channel_id = response['items'][0]['id']
        print(f"Found channel ID for '{channel_name}': {channel_id}")
        return channel_id

    response = youtube.search().list(
        part='snippet',
        q=channel_name,
        type='channel',
        maxResults=1
    ).execute()

    if response.get('items'):
        channel_id = response['items'][0]['snippet']['channelId']
        print(f"Found channel ID for '{channel_name}': {channel_id}")
        return channel_id

    print(f"Channel '{channel_name}' not found")
    return None


def resolve_channel_identifier(youtube, channel_input, cache):
    """Resolve a channel identifier.

    If the input is already a channel ID (starts with 'UC' or is embedded in a '/channel/<id>' URL)
    return it directly. Otherwise, treat the input as a channel name/handle and search for it.
    """
    if not channel_input:
        return None

    raw = str(channel_input).strip()

    # Detect channel URL with /channel/<id>
    m = re.search(r"/channel/([A-Za-z0-9_-]+)", raw)
    if m:
        channel_id = m.group(1)
        print(f"Detected channel ID in URL for '{channel_input}': {channel_id}")
        return channel_id

    # If it looks like a channel ID (most start with 'UC'), return it
    if raw.startswith('UC') and re.match(r'^UC[0-9A-Za-z_-]{8,}$', raw):
        print(f"Using provided channel ID: {raw}")
        return raw

    # Otherwise assume it's a handle or display name; strip leading @ if present
    search_name = raw.lstrip('@')
    if search_name not in cache:
        channel_id = get_channel_id(youtube, search_name)
        if not channel_id:
            return None
        cache[search_name] = channel_id
    return cache[search_name]


def get_channel_videos(youtube, channel_id, max_results=5000, known_ids=frozenset()):
    """Fetch a channel's videos and shorts, skipping those in known_ids.

    The uploads playlist is listed newest first, so paging stops at the first
    page that holds nothing new. API errors are raised: keeping a partial result
    would leave a gap that later incremental runs never go back to.
    """
    response = youtube.channels().list(part='contentDetails', id=channel_id).execute()

    if not response.get('items'):
        print(f"No channel found with ID: {channel_id}")
        return []

    uploads_playlist_id = response['items'][0]['contentDetails']['relatedPlaylists']['uploads']
    videos = []
    next_page_token = None

    while True:
        try:
            playlist_response = youtube.playlistItems().list(
                part='snippet',
                playlistId=uploads_playlist_id,
                maxResults=50,
                pageToken=next_page_token
            ).execute()
        except HttpError as e:
            if e.resp.status == 404:  # channel without any upload
                break
            raise

        new_ids = [item['snippet']['resourceId']['videoId']
                   for item in playlist_response.get('items', [])]
        new_ids = [video_id for video_id in new_ids if video_id not in known_ids]

        if not new_ids:
            break

        # Get detailed video information
        videos_response = youtube.videos().list(
            part='snippet,contentDetails,statistics',
            id=','.join(new_ids)
        ).execute()

        # Extract video details
        for video in videos_response['items']:
            video_data = {
                'title': video['snippet']['title'],
                'description': video['snippet']['description'],
                'tags': video['snippet'].get('tags', []),
                'youtube_link': f"https://www.youtube.com/watch?v={video['id']}",
                'published_at': video['snippet']['publishedAt'],
                'channel_title': video['snippet']['channelTitle'],
                'video_id': video['id'],
                'duration': video['contentDetails']['duration'],
                'view_count': video['statistics'].get('viewCount', 0),
                'like_count': video['statistics'].get('likeCount', 0),
                'comment_count': video['statistics'].get('commentCount', 0),
                'thumbnail': video['snippet']['thumbnails']['high']['url'],
                'default_language': video['snippet'].get('defaultLanguage', 'unknown'),
                'default_audio_language': video['snippet'].get('defaultAudioLanguage', 'unknown')
            }
            # Add channel name explicitly
            video_data['channel_name'] = video['snippet']['channelTitle']
            videos.append(video_data)

        next_page_token = playlist_response.get('nextPageToken')

        # Check if we've reached the max results or no more pages
        if not next_page_token or (max_results and len(videos) >= max_results):
            break

    print(f"Fetched {len(videos)} videos from channel")
    return videos[:max_results] if max_results else videos


def scrape_channels(youtube, channel_names, max_results_per_channel=5000, known_ids=frozenset()):
    """Scrape the given channels. Returns (videos, names of the channels that failed)."""
    all_videos = []
    failed = []
    cache = load_json(CHANNEL_IDS_FILE, {})

    for channel_name in channel_names:
        print(f"\n{'='*60}")
        print(f"Processing channel: {channel_name}")
        print(f"{'='*60}")

        try:
            # Resolve channel identifier (accept raw IDs, channel URLs, or handles)
            channel_id = resolve_channel_identifier(youtube, channel_name, cache)
            if channel_id:
                all_videos.extend(get_channel_videos(
                    youtube, channel_id, max_results_per_channel, known_ids))
                print(f"Total videos collected so far: {len(all_videos)}")
        except Exception as e:
            print(f"Skipping '{channel_name}' after an error: {e}")
            failed.append(channel_name)

    save_to_json(cache, CHANNEL_IDS_FILE)
    return all_videos, failed


def load_json(filename, default):
    """Read a JSON file, or return default if it does not exist."""
    if not os.path.exists(filename):
        return default
    with open(filename, 'r', encoding='utf-8') as f:
        return json.load(f)


def save_to_json(data, filename='bjj_videos.json'):
    """Save data to a JSON file (written aside first so a crash cannot truncate it)"""
    temp_name = filename + '.tmp'
    with open(temp_name, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(temp_name, filename)
    print(f"\n{'='*60}")
    print(f"Data saved to {filename}")
    print(f"Total entries: {len(data)}")
    print(f"{'='*60}")


def merge_videos(new, existing):
    """Combine two lists, one entry per video; entries in new win."""
    merged = {}
    for video in new + existing:
        merged.setdefault(video['youtube_link'], video)
    return list(merged.values())


def extract_athletes_from_title(title: str):
    """Try to extract athlete names from titles using common separators like 'vs', 'v.', 'vs.' or '-'.

    This function aggressively strips trailing event info from each side. It:
    - removes parenthetical content
    - splits on common separators (|, -, :, —, –) and keeps the first segment
    - removes trailing keywords like 'Highlights', 'Full Match', event names like 'IBJJF', 'ADCC'
    - strips year tokens like '2023'
    - attempts to capture a leading name phrase using a capitalized-word heuristic
    """
    if not title:
        return []

    # Normalize spacing / NBSP
    t = title.replace('\xa0', ' ').strip()

    # Acceptable separators to split the main title into two sides
    separators = [r" vs ", r" v. ", r" vs. ", r" v "]

    def remove_parens(s: str) -> str:
        return re.sub(r"\(.*?\)", "", s).strip()

    def remove_trailing_event_info(s: str) -> str:
        # Cut on common secondary separators and keep the first chunk
        s = re.split(r"\|| — | – | - |:|\u2013|\u2014", s)[0]
        # Remove common trailing words that indicate events or extras
        s = re.sub(r"\b(Highlights|Highlight|Full Match|Full Fight|Replay|Semifinal|Final|Quarterfinal|Quarter-finals|Round\s*\d+|ADCC|IBJJF|Polaris|Eternal|202\d)\b", "", s, flags=re.I)
        # Remove standalone year tokens
        s = re.sub(r"\b20\d{2}\b", "", s)
        return s.strip()

    def leading_name_hint(s: str) -> str:
        # Try to extract a leading name (allow small particles like 'de', 'da', 'van') up to 5 words
        m = re.match(r"^([A-Z][\w'\.-]+(?:\s+(?:[A-Z][\w'\.-]+|de|da|do|dos|van|von|la|le|del|di)){0,4})", s)
        if m:
            return m.group(1).strip()
        # If no capitalized match, fallback to the cleaned string
        return s.strip()

    # Try separators in order
    for sep in separators:
        if sep in t:
            parts = [p.strip() for p in re.split(re.escape(sep), t, maxsplit=1) if p.strip()]
            if len(parts) >= 2:
                left = remove_parens(parts[0])
                right = remove_parens(parts[1])

                left = remove_trailing_event_info(left)
                right = remove_trailing_event_info(right)

                # Try to extract a more focused name from each side
                a1 = leading_name_hint(left)
                a2 = leading_name_hint(right)

                # Validate that these look like names (contain letters)
                if re.search(r"[A-Za-z]", a1) and re.search(r"[A-Za-z]", a2):
                    return [a1, a2]

    # Fallback regex: 'Name1 vs Name2' anywhere in title
    m = re.search(r"([A-Z][\w'\.-]+(?:\s+[A-Z][\w'\.-]+)*)\s+vs\.?\s+([A-Z][\w'\.-]+(?:\s+[A-Z][\w'\.-]+)*)", t, flags=re.I)
    if m:
        return [m.group(1).strip(), m.group(2).strip()]

    return []


def simplify_video(video):
    """Keep only the fields the web app needs."""
    return {
        'channel_name': video['channel_name'],
        'title': video['title'],
        'description': video['description'],
        'tags': video['tags'],
        'youtube_link': video['youtube_link'],
        'view_count': int(video.get('view_count', 0)),
        'language': video.get('default_audio_language', video.get('default_language', 'unknown'))
    }


def simplify_fight_video(video):
    return {**simplify_video(video), 'athletes': extract_athletes_from_title(video['title'])}


def update_dataset(youtube, channel_names, output_file, simplify,
                   max_results_per_channel, full, raw_file=None):
    """Scrape channels into output_file. Returns False if every channel failed.

    Incremental: only unknown videos are fetched and added to the file.
    Full: everything is fetched again and replaces the file. If some channels
    failed, older entries are kept so that nothing is lost.
    """
    existing = load_json(output_file, [])
    known_ids = set() if full else {v['youtube_link'].split('v=')[-1] for v in existing}

    videos, failed = scrape_channels(youtube, channel_names, max_results_per_channel, known_ids)

    if failed:
        print(f"\nWARNING: {len(failed)} channel(s) failed: {', '.join(failed)}")

    if not videos:
        print("\nNo new videos were collected.")
        return len(failed) < len(channel_names)

    if full and raw_file and not failed:
        save_to_json(videos, raw_file)

    new = [simplify(video) for video in videos]
    keep = existing if (not full or failed) else []
    merged = merge_videos(new, keep)
    for video in merged:
        video['description'] = (video.get('description') or '')[:MAX_DESCRIPTION_CHARS]
    save_to_json(merged, output_file)
    return True


def main():
    """Main execution function - by default alternates between technique and fight channels based on day of week"""
    import datetime

    parser = argparse.ArgumentParser(description='Fetch BJJ videos from YouTube.')
    parser.add_argument('--full', action='store_true',
                        help='re-fetch every video instead of only the new ones')
    parser.add_argument('--target', choices=['auto', 'technique', 'fight', 'all'], default='auto',
                        help='which channels to scrape (auto: depends on the day of week)')
    args = parser.parse_args()

    if not API_KEY:
        sys.exit("ERROR: set the YOUTUBE_API_KEY environment variable. "
                 "Get a key from https://console.cloud.google.com/")

    target = args.target
    if target == 'auto':
        # Monday=0 ... Sunday=6: Mon, Wed, Fri, Sun -> technique; Tue, Thu, Sat -> fight
        target = 'technique' if datetime.datetime.now().weekday() % 2 == 0 else 'fight'

    youtube = get_youtube_service()
    mode = 'FULL refresh' if args.full else 'new videos only'
    ok = True

    if target in ('technique', 'all'):
        print(f"Scraping TECHNIQUE channels ({mode})")
        ok &= update_dataset(youtube, BJJ_CHANNELS, 'bjj_videos_simple.json', simplify_video,
                             5000, args.full, raw_file='bjj_videos.json')

    if target in ('fight', 'all'):
        print(f"Scraping FIGHT channels ({mode})")
        ok &= update_dataset(youtube, FIGHT_CHANNELS, 'fight_simple.json', simplify_fight_video,
                             20000, args.full)

    if not ok:
        sys.exit("ERROR: every channel failed (quota or network problem?)")


if __name__ == '__main__':
    main()
