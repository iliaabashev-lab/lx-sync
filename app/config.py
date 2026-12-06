import os
import re
MSK_OFFSET_H = 3
PHASES = [(1, 14, 1, 1, 0), (15, 28, 2, 2, 1), (29, 42, 3, 3, 1)]
DEFAULT_LEVEL = 3
WINDOW_MSK = (12 * 60, 23 * 60 + 30)
SCHEDULE_LEAD_MIN = 15

def quota_for_day(day: int, level: int=DEFAULT_LEVEL) -> dict:
    day, level = (max(1, int(day)), max(1, min(5, int(level))))
    posts = reels = level
    original = 1 if level < 4 else 2
    for first, last, p, r, o in PHASES:
        if day >= first and (last is None or day <= last):
            posts, reels, original = (p, r, o)
            break
    posts, reels = (min(posts, level), min(reels, level))
    return {'post': posts, 'reel': reels, 'original': min(original, reels)}
VIDEO_MAX_AGE_H = 72
VIDEO_MEGA_MAX_AGE_H = 168
VIDEO_MEGA_MIN_VIEWS = 500000
NEWS_MAX_AGE_H = 72
NEWS_HARD_MAX_AGE_H = 168
PACKAGE_TTL_H = {'post': 22, 'reel': 30, 'raw': 7 * 24}
PENDING_TTL_H = 30
REEL_MIN_SEC = 6
REEL_MAX_SEC = 90
ORIGINAL_REEL_TARGET_SEC = (22, 40)
LONG_POST_CHARS = (1500, 2100)
SHORT_POST_CHARS = (350, 800)
IG_CAPTION_LIMIT = 2200
YOUTUBE_QUERIES = ['humanoid robot', 'humanoid robot demo', 'Unitree G1 humanoid', 'Boston Dynamics Atlas', 'Figure AI humanoid', 'Tesla Optimus', 'delivery robot', 'robot dog', '人形机器人', 'ヒューマノイド ロボット']
HUMANOID_RE = re.compile('humanoid|гуманоид|человекоподоб|андроид|optimus|figure ?0\\d|figure ai|atlas|unitree (g1|h1|h2|r1)|agibot|ubtech|walker s|1x neo|neo gamma|apptronik|apollo|agility|digit|fourier|engineai|booster t1|kepler|galbot|astribot|xpeng iron|人形机器人|ヒューマノイド', re.I)
REEL_SUBJECT_RE = re.compile(HUMANOID_RE.pattern + '|delivery robot|courier robot|робот.курьер|робот.доставщик|доставк\\w* робот|robot ?dog|робособак|quadruped|четвероног|spot|unitree (go2|b2|a2)|配送机器人|机器狗|配達ロボット', re.I)
REDDIT_SUBS = ['robotics', 'singularity', 'Futurology', 'interestingasfuck', 'nextfuckinglevel', 'Damnthatsinteresting', 'BeAmazed', 'Unitree']
RSS_FEEDS = ['https://www.therobotreport.com/feed/', 'https://www.therobotreport.com/category/robots-platforms/humanoids/feed/', 'https://spectrum.ieee.org/feeds/topic/robotics.rss', 'https://techcrunch.com/category/robotics/feed/', 'https://www.sciencedaily.com/rss/computers_math/robotics.xml', 'https://interestingengineering.com/rss', 'https://electrek.co/feed/', 'https://www.theverge.com/rss/index.xml', 'https://cnevpost.com/feed/', 'https://www.scmp.com/rss/36/feed', 'https://humanoidsdaily.com/feed', 'https://www.humanoid.guide/feed/', 'https://www.engadget.com/rss.xml', 'https://arstechnica.com/feed/', 'https://habr.com/ru/rss/hubs/robot/articles/']
TOPIC_RE = re.compile('robot|humanoid|unitree|optimus|boston dynamics|figure (ai|0\\d)|agibot|ubtech|astribot|\\b1x\\b|neo gamma|agility|apptronik|quadruped|exoskeleton|робот|андроид|гуманоид|робособак|机器人|ロボット', re.I)
OFFICIAL_CHANNELS = ['Unitree Robotics', 'Boston Dynamics', 'Figure AI', 'Tesla Optimus', '1X Technologies', 'Agility Robotics', 'UBTECH Robotics', 'Apptronik', 'Fourier Robotics', 'EngineAI Robotics', 'LimX Dynamics', 'Booster Robotics', 'AgiBot', 'Pudu Robotics', 'DEEP Robotics', 'XPENG']
OFFICIAL_SOURCES = ['unitree', 'boston dynamics', 'figure', 'tesla', 'optimus', '1x', 'agibot', 'ubtech', 'astribot', 'agility robotics', 'apptronik', 'sanctuary', 'fourier', 'xpeng', 'engineai', 'kepler', 'galbot', 'limx', 'deep robotics', 'booster robotics', 'toyota research', 'honda', 'kawasaki', 'mentee', 'neura robotics', 'pal robotics', 'pudu', 'dobot', 'leju']
GEMINI_MODEL = os.getenv('GEMINI_MODEL') or 'gemini-3.8-flash'
GEMINI_MIN_INTERVAL_S = float(os.getenv('GEMINI_MIN_INTERVAL_S', '4.5'))
GROQ_TEXT_MODELS = ['openai/gpt-oss-120b', 'llama-3.3-70b-versatile']
GROQ_STT_MODEL = os.getenv('GROQ_STT_MODEL', 'whisper-large-v3')
TTS_VOICE = os.getenv('TTS_VOICE', 'ru-RU-DmitryNeural')
TTS_RATE = os.getenv('TTS_RATE', '+8%')
RUN_BUDGET_MIN = float(os.getenv('RUN_BUDGET_MIN', '38'))
SLOP_GATE = 22
QUEUE_TAG = 'v0'
