import os
from pathlib import Path
import requests
from .media import ff
from .util import log
UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
OUT = Path(os.getenv('RUNNER_TEMP', '.')) / 'srccheck'

def grab(name, url, playlist=False):
    import yt_dlp
    folder = OUT / name
    folder.mkdir(parents=True, exist_ok=True)
    opts = {'quiet': True, 'no_warnings': True, 'outtmpl': str(folder / 'v.%(ext)s'), 'merge_output_format': 'mp4', 'format': 'bv*+ba/b', 'socket_timeout': 30, 'retries': 1, 'max_filesize': 150 * 1024 * 1024, 'playlist_items': '1', 'noplaylist': not playlist}
    try:
        with yt_dlp.YoutubeDL(opts) as y:
            y.extract_info(url)
        f = next(folder.glob('v.*'))
        i = ff.probe(f)
        log(f"[{name}] OK {i['w']}×{i['h']} {i['duration']:.0f} с звук={i['audio']} | {url}")
    except Exception as e:
        log(f'[{name}] НЕТ: {str(e)[:220]} | {url}')

def main():
    grab('youtube', 'https://www.youtube.com/watch?v=8YRntORozvc')
    try:
        r = requests.get('https://www.reddit.com/r/robotics/top.json', params={'t': 'week', 'limit': 50}, headers={'User-Agent': 'robofarm/1.0 (content research)'}, timeout=20)
        vids = [c['data'] for c in r.json()['data']['children'] if c['data'].get('is_video')] if r.ok else []
        log(f'[reddit-json] статус {r.status_code}, видео {len(vids)}')
        if vids:
            grab('reddit', 'https://www.reddit.com' + vids[0]['permalink'])
    except Exception as e:
        log(f'[reddit-json] НЕТ: {str(e)[:200]}')
    try:
        r = requests.get('https://api.dailymotion.com/videos', timeout=20, params={'search': 'humanoid robot', 'sort': 'visited-week', 'limit': 10, 'fields': 'id,title,views_total,duration,height,url'})
        items = r.json().get('list', []) if r.ok else []
        log(f'[dailymotion-api] статус {r.status_code}, роликов {len(items)}: ' + '; '.join((f"{x['title'][:40]} ({x.get('height')}p, {x.get('views_total')})" for x in items[:5])))
        if items:
            grab('dailymotion', items[0]['url'])
    except Exception as e:
        log(f'[dailymotion-api] НЕТ: {str(e)[:200]}')
    grab('bilibili', 'bilisearch1:人形机器人', playlist=True)
    grab('tiktok', 'https://www.tiktok.com/@unitreerobotics', playlist=True)
    grab('vimeo', 'https://vimeo.com/channels/staffpicks', playlist=True)
if __name__ == '__main__':
    main()
