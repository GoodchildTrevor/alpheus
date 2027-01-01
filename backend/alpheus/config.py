"""Constants and names of environment variables for the Alpheus backend.

Only plain values live here, so tests can import this module without any framework.
Secrets never live here: the module holds only the names of the variables that carry them.
"""

from pathlib import Path

# --- Environment variable names ---------------------------------------------------------

# SQLAlchemy database URL. The value contains the database password: never log it.
ENV_DATABASE_URL = "ALPHEUS_DATABASE_URL"
# Telegram API id, an integer from my.telegram.org. Secret.
ENV_TELEGRAM_API_ID = "ALPHEUS_TELEGRAM_API_ID"
# Telegram API hash from my.telegram.org. Secret.
ENV_TELEGRAM_API_HASH = "ALPHEUS_TELEGRAM_API_HASH"
# Path of the Telethon session file. The file gives full access to the Telegram account.
ENV_TELEGRAM_SESSION = "ALPHEUS_TELEGRAM_SESSION"
# Optional proxy URL for Telegram, for example socks5://127.0.0.1:10808. May hold a password.
ENV_TELEGRAM_PROXY = "ALPHEUS_TELEGRAM_PROXY"
# Optional start of the proxy's process name (for example xray). When set,
# each new Telegram connection uses the port this process listens on at the proxy's host,
# because some proxy apps pick a new port on every start.
ENV_TELEGRAM_PROXY_PROCESS = "ALPHEUS_TELEGRAM_PROXY_PROCESS"
# Optional pause between two Telegram collection cycles, in seconds.
ENV_POLL_INTERVAL_SECONDS = "ALPHEUS_POLL_INTERVAL_SECONDS"
# VK access token of the user account. Secret.
ENV_VK_TOKEN = "ALPHEUS_VK_TOKEN"
# Optional folder for downloaded post images; DEFAULT_MEDIA_DIR otherwise.
ENV_MEDIA_DIR = "ALPHEUS_MEDIA_DIR"
# Base URL of an OpenAI-compatible API that serves embeddings (LiteLLM), ending in /v1.
ENV_EMBEDDINGS_URL = "ALPHEUS_EMBEDDINGS_URL"
# Optional number of days posts are kept (counted from their collection); unset = no cleanup.
ENV_KEEP_DAYS = "ALPHEUS_KEEP_DAYS"
# Optional model name as the embeddings API knows it; DEFAULT_EMBEDDINGS_MODEL otherwise.
ENV_EMBEDDINGS_MODEL = "ALPHEUS_EMBEDDINGS_MODEL"
# Optional API key of the embeddings API; SECRET_EMBEDDINGS_KEY in the store otherwise.
ENV_EMBEDDINGS_KEY = "ALPHEUS_EMBEDDINGS_KEY"
# Optional pause between two VK collection cycles, in seconds.
ENV_VK_POLL_INTERVAL_SECONDS = "ALPHEUS_VK_POLL_INTERVAL_SECONDS"
# Optional log level name, one of LOG_LEVELS.
ENV_LOG_LEVEL = "ALPHEUS_LOG_LEVEL"
# Optional number of newest posts the first collection of a new source takes, the same for
# Telegram, VK and RSS; unset = TELEGRAM_BACKFILL_LIMIT, VK_WALL_PAGE_SIZE, RSS_BACKFILL_LIMIT.
ENV_BACKFILL_LIMIT = "ALPHEUS_BACKFILL_LIMIT"

# --- Credential store -------------------------------------------------------------------

# Prefix of the entries in the operating system's credential store (Windows Credential
# Manager on the owner's PC). Each key is its own entry, "<prefix>/<key name>", so the
# entries are easy to find and delete there. Changing it hides the keys saved before.
CREDENTIAL_SERVICE = "alpheus"
# Name of the Telegram API id in the credential store. ENV_TELEGRAM_API_ID wins over it.
SECRET_TELEGRAM_API_ID = "telegram-api-id"
# Name of the Telegram API hash in the credential store. ENV_TELEGRAM_API_HASH wins over it.
SECRET_TELEGRAM_API_HASH = "telegram-api-hash"
# Name of the VK access token in the credential store. ENV_VK_TOKEN wins over it.
SECRET_VK_TOKEN = "vk-token"
# Name of the embeddings API key (LiteLLM) in the credential store. ENV_EMBEDDINGS_KEY wins.
SECRET_EMBEDDINGS_KEY = "embeddings-key"
# Every key the `secret-*` commands accept, with the label shown in the hidden prompt.
SECRET_LABELS = {
    SECRET_TELEGRAM_API_ID: "Telegram API id",
    SECRET_TELEGRAM_API_HASH: "Telegram API hash",
    SECRET_VK_TOKEN: "VK access token",
    SECRET_EMBEDDINGS_KEY: "Embeddings API key (LiteLLM)",
}
# Log level of the `secret-*` commands. Their output already says what happened, so the
# INFO line about each key read from the store would only repeat it.
SECRET_COMMAND_LOG_LEVEL = "WARNING"

# --- Logging ----------------------------------------------------------------------------

# Format of every log line written by the entry points.
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# Level used when ENV_LOG_LEVEL is not set.
DEFAULT_LOG_LEVEL = "INFO"
# Level names accepted in ENV_LOG_LEVEL.
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
# Third-party loggers that write too much at INFO; they are raised to WARNING.
QUIET_LOGGERS = ("telethon", "httpx", "httpcore")

# --- Platforms and content types --------------------------------------------------------

# Value of ``sources.platform`` for Telegram channels.
PLATFORM_TELEGRAM = "telegram"
# Value of ``sources.platform`` for VK communities.
PLATFORM_VK = "vk"
# Value of ``sources.platform`` for RSS and Atom feeds of sites.
PLATFORM_RSS = "rss"
# Platforms that have a collector, in the order the command line handles them.
COLLECTOR_PLATFORMS = (PLATFORM_TELEGRAM, PLATFORM_VK, PLATFORM_RSS)

# Loading older posts of one channel on the reader's request (the button at the feed end).
# The collector handles a request at its next new-source check, within about a minute.
# Platforms that can give older posts; a site feed has only its latest entries.
OLDER_POSTS_PLATFORMS = (PLATFORM_TELEGRAM, PLATFORM_VK)
# Largest number of older posts stored for one request.
OLDER_POSTS_LIMIT = 50
# States of a request (``older_posts_requests.status``).
OLDER_STATUS_PENDING = "pending"
OLDER_STATUS_DONE = "done"
# The platform has no posts older than the stored ones.
OLDER_STATUS_EXHAUSTED = "exhausted"
OLDER_STATUS_FAILED = "failed"
OLDER_STATUS_MAX_LENGTH = 16
# VK walls have no "older than this id" filter, so the wall is read from about the
# position of the oldest stored post: the number of stored posts minus this margin, which
# covers posts deleted from the wall since they were stored.
VK_OLDER_OFFSET_MARGIN = 20
# Posts read twice at the border of two wall pages while loading older posts, so a post
# deleted above between two wall.get calls does not push a post past the border unseen.
VK_OLDER_PAGE_OVERLAP = 5

# Cleanup of old posts (ENV_KEEP_DAYS). Saved posts and posts filed in a folder by hand are
# kept; a switched-off source left without posts is deleted with them.
# Smallest allowed number of days, so a typo such as 1 cannot empty the feed.
MIN_KEEP_DAYS = 7
# Pause between two cleanups.
CLEANUP_INTERVAL_SECONDS = 24 * 3600
# Allowed range of ENV_BACKFILL_LIMIT. The top is one VK wall page, which the first VK
# collection reads (VK_WALL_PAGE_SIZE).
MIN_BACKFILL_LIMIT = 1
MAX_BACKFILL_LIMIT = 50

# Settings file of export-settings / import-settings (moving to another database).
# Marker and version written into the file; import refuses other files and newer versions.
TRANSFER_FORMAT = "alpheus-settings"
TRANSFER_FORMAT_VERSION = 1
# The pause is measured on the wall clock in steps of this length, so a computer that slept
# through the time for a cleanup runs it soon after waking.
CLEANUP_CHECK_SECONDS = 3600
# Number of posts deleted in one statement (SQLite limits the number of query parameters).
CLEANUP_BATCH_SIZE = 500
# Value of ``feed_items.content_type`` for an ordinary post.
CONTENT_TYPE_POST = "post"

# --- API --------------------------------------------------------------------------------

# Title shown in the generated OpenAPI documentation.
APP_TITLE = "Alpheus"
# Path prefix of every API route; the frontend proxy forwards this prefix to the backend.
API_PREFIX = "/api"
# Feed views: everything, only unread items, only saved items.
FEED_VIEW_ALL = "all"
FEED_VIEW_UNREAD = "unread"
FEED_VIEW_SAVED = "saved"
# Number of feed items in one page when the client does not ask for a size.
FEED_PAGE_SIZE_DEFAULT = 30
# Largest page size a client may ask for.
FEED_PAGE_SIZE_MAX = 100
# Separator between the timestamp and the item id inside a pagination cursor.
FEED_CURSOR_SEPARATOR = "_"
# Longest search text accepted by the feed endpoint, in characters.
SEARCH_QUERY_MAX_LENGTH = 200
# Escape character for LIKE patterns built from user input.
LIKE_ESCAPE_CHAR = "\\"
# Largest number of item ids accepted by one "mark as read" request.
MARK_READ_MAX_IDS = 500

# Longest folder name, in characters.
FOLDER_NAME_MAX_LENGTH = 100
# Longest muted word or phrase the reader can enter, in characters.
MUTED_PHRASE_MAX_LENGTH = 100
# The channel page counts the posts of this many last days as "per week".
SOURCE_STATS_RECENT_DAYS = 7

# --- Collector --------------------------------------------------------------------------

# Pause between two Telegram cycles when ENV_POLL_INTERVAL_SECONDS is not set. A feed read a
# few times a day needs no faster polling; a longer pause loses nothing, it only delays posts.
DEFAULT_POLL_INTERVAL_SECONDS = 3600
# Shortest allowed pause between Telegram cycles; a shorter one risks flood limits.
MIN_POLL_INTERVAL_SECONDS = 60
# Pause between two VK cycles when ENV_VK_POLL_INTERVAL_SECONDS is not set.
# VK limits the number of wall.get calls per day, so VK is polled less often.
DEFAULT_VK_POLL_INTERVAL_SECONDS = 3600
# Shortest allowed pause between VK cycles.
MIN_VK_POLL_INTERVAL_SECONDS = 300
# Longest error text stored in ``sources.last_error``, in characters.
LAST_ERROR_MAX_LENGTH = 500

# --- Telegram ---------------------------------------------------------------------------

# Session file used when ENV_TELEGRAM_SESSION is not set; relative to the working directory.
DEFAULT_TELEGRAM_SESSION = "data/telegram.session"
# Proxy URL schemes that Telethon (through python-socks) can use.
TELEGRAM_PROXY_SCHEMES = ("socks5", "socks4", "http")
# Value of ENV_TELEGRAM_PROXY that means "the Windows system proxy as it is now": it is read
# before each connection, so Alpheus follows whichever VPN app is switched on.
TELEGRAM_PROXY_SYSTEM = "system"
# Pause between two channels inside one cycle, in seconds; keeps the request rate low.
TELEGRAM_CHANNEL_PAUSE_SECONDS = 1.0
# Number of latest messages loaded from a channel that was never collected before.
TELEGRAM_BACKFILL_LIMIT = 50
# Largest number of new messages loaded from one channel in one cycle.
# Older unread messages are loaded by the next cycles, so nothing is skipped.
TELEGRAM_BATCH_LIMIT = 200
# Telethon sleeps by itself for flood waits up to this many seconds; longer ones are raised.
TELEGRAM_FLOOD_SLEEP_THRESHOLD_SECONDS = 60
# Public address of a channel that has a username.
TELEGRAM_CHANNEL_URL_TEMPLATE = "https://t.me/{handle}"
# Address of a post in a channel that has a username.
TELEGRAM_PUBLIC_POST_URL_TEMPLATE = "https://t.me/{handle}/{message_id}"
# Address of a post in a channel without a username; it opens only for members.
TELEGRAM_PRIVATE_POST_URL_TEMPLATE = "https://t.me/c/{channel_id}/{message_id}"
# A channel added by link is stored with this prefix and its username as the external id
# until the collector learns the numeric id ("@durov").
TELEGRAM_PENDING_ID_PREFIX = "@"
# How often the collector looks for channels added by link and not collected yet, in
# seconds. The Telegram connection is opened only when there is such a channel.
TELEGRAM_NEW_SOURCE_CHECK_SECONDS = 60

# --- RSS and Atom feeds -----------------------------------------------------------------

# Pause between two full RSS cycles, in seconds.
RSS_POLL_INTERVAL_SECONDS = 3600
# How often the RSS collector looks for feeds added but never collected, in seconds.
RSS_NEW_SOURCE_CHECK_SECONDS = 60
# Number of newest entries taken from a feed at its first collection; later cycles take
# every entry that is not stored yet.
RSS_BACKFILL_LIMIT = 20
# Time limit of one feed or page download, in seconds.
RSS_TIMEOUT_SECONDS = 30.0
# Largest feed or page that is read, in bytes; some feeds hold years of entries.
RSS_MAX_BYTES = 10 * 1024 * 1024
# Longest text kept from one entry (title and summary); longer text is cut with "…".
RSS_TEXT_MAX_CHARS = 4000
# Sent with every request: some sites refuse requests without a browser-like name.
RSS_USER_AGENT = "Mozilla/5.0 (compatible; Alpheus feed reader)"
# Link types that mark a site's feed in its page: <link rel="alternate" type="...">.
RSS_FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/rdf+xml")
# Pause between two feeds inside one cycle, in seconds.
RSS_SOURCE_PAUSE_SECONDS = 1.0

# Adding sources by link (the "+" in the sidebar).
# Largest number of links in one request.
ADD_SOURCE_MAX_LINKS = 50
# Telegram link: t.me/name, telegram.me/name, t.me/s/name, a post link t.me/name/123, or
# @name. Group "name" is the username. Case-insensitive.
TELEGRAM_LINK_PATTERN = (
    r"^(?:(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?|@)"
    r"(?P<name>[a-z][a-z0-9_]{3,31})(?:/\d+)?/?(?:[?#].*)?$"
)
# Invite link of a private channel: it cannot be read without joining.
TELEGRAM_INVITE_LINK_PATTERN = r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:\+|joinchat/)"
# Message attributes that mark an attachment, with the attachment type stored for each.
# The order matters: a GIF also counts as a video and every media file as a document,
# so the more specific attribute must come first.
TELEGRAM_ATTACHMENT_ATTRIBUTES = (
    ("photo", "photo"),
    ("gif", "gif"),
    ("video", "video"),
    ("voice", "voice"),
    ("audio", "audio"),
    ("poll", "poll"),
    ("document", "file"),
)

# --- VK ---------------------------------------------------------------------------------

# Base address of the VK API; the method name is appended to it.
VK_API_URL = "https://api.vk.com/method/"
# API version sent with every request; it fixes the shape of the responses.
VK_API_VERSION = "5.199"
# Time limit of one HTTP request to the API, in seconds.
VK_REQUEST_TIMEOUT_SECONDS = 20.0

# Embeddings (OpenAI-compatible API, e.g. LiteLLM in front of Ollama).
DEFAULT_EMBEDDINGS_MODEL = "qwen3-embedding"
EMBEDDINGS_PATH = "/embeddings"
# Texts sent in one request.
EMBEDDINGS_BATCH_SIZE = 32
# A first request can load the model on the GPU, which takes a while.
EMBEDDINGS_TIMEOUT_SECONDS = 120.0
# Characters of a post sent for embedding; posts are shorter than the models' input limits.
EMBEDDINGS_MAX_TEXT_CHARS = 8000
# Shown in errors instead of the response body, which can be long.
EMBEDDINGS_ERROR_TEXT_CHARS = 300
# Texts of the `embeddings-check` command: two retellings of one event and one other text.
EMBEDDINGS_CHECK_TEXTS = (
    "Группа объявила концерт в Москве 12 декабря, билеты уже в продаже.",
    "12 декабря музыканты выступят в столице: продажа билетов открыта.",
    "Учёные нашли в Египте гробницу времён Нового царства.",
)

# Events: posts about one event from several channels, shown as one card on request.
# Qwen3 embedding instruction: with it the vector describes the event, not the kind of post
# (tested 2026-11-26 on 41 pairs marked by the reader: AUC 0.91 with it, 0.86 without).
EVENTS_INSTRUCTION = (
    "Instruct: Identify the news event, announcement or job opening this post is about\nQuery: "
)
# Stored with every vector; a new value (other model or instruction) embeds the posts again.
EVENTS_EMBEDDING_VERSION = "instructed-v1"
# Shorter posts are mostly a picture with a caption; they are not grouped.
EVENTS_MIN_TEXT_CHARS = 40
# A post joins an event when its similarity to the event's centre is at least this.
# At 0.82 the reader's marks gave 12 of 16 right joins and 1 wrong join of 25.
EVENTS_JOIN_THRESHOLD = 0.82
# The grouping first compares a post with all open groups at once in float32. Every group
# that comes out above the threshold minus this margin is compared again in float64, so
# float32 rounding (below 0.0001 for vectors of 1,024 numbers) never decides the result.
EVENTS_SIMILARITY_MARGIN = 0.001
# An event takes posts for at most this many hours after its first post, so a long story
# does not grow without end.
EVENTS_MAX_SPAN_HOURS = 72
# Events are built again over the posts of this many recent days; older events stay as
# they are.
EVENTS_WINDOW_DAYS = 7
# An event is shown only when posts of at least this many channels are in it.
EVENTS_MIN_SOURCES = 2
# Longest event title, in characters; it is taken from the post closest to the centre.
EVENTS_TITLE_MAX_CHARS = 140
# The collector updates events this long after it starts (so the first cycles can finish),
# then once per Telegram interval.
EVENTS_FIRST_DELAY_SECONDS = 300
# "Add to event": events offered for a post start or end at most this many days from it.
EVENTS_CANDIDATE_DAYS = 3
# "Add to event": largest number of events offered, the most similar first.
EVENTS_CANDIDATE_LIMIT = 10

# --- Collector status (shown in the sidebar) ---
# Names of the status rows: the two platforms and the events update.
STATUS_EVENTS = "events"
# A part counts as stale when its last success is older than this many intervals plus the
# grace time (a cycle itself takes minutes).
STATUS_STALE_INTERVALS = 2
STATUS_STALE_GRACE_SECONDS = 300
# Longest error text kept in a status row.
STATUS_ERROR_MAX_CHARS = 500

# --- Search by word forms ---
# Posts indexed per transaction when the API fills the index of older posts.
SEARCH_INDEX_BATCH_SIZE = 200

# Post images. Cards show at most this many previews.
PREVIEWS_PER_POST = 4
# A preview is the smallest image size at least this wide (pixels), else the largest one.
# For Telegram this applies to the thumbnails of videos, GIFs and files; photos follow
# TELEGRAM_PHOTO_MIN_SIDE.
VK_PREVIEW_MIN_WIDTH = 320
TELEGRAM_PREVIEW_MIN_WIDTH = 320
# A Telegram photo is saved once, as the smallest size whose longest side is at least this
# (pixels), else the largest one. The cards and the picture viewer both show that file.
TELEGRAM_PHOTO_MIN_SIDE = 800
# Attachment types whose saved Telegram picture the viewer opens large; the other types only
# have a thumbnail. Names come from TELEGRAM_ATTACHMENT_ATTRIBUTES and "link".
TELEGRAM_LARGE_ATTACHMENT_TYPES = ("photo", "link")
# The viewer's VK picture is the smallest size whose longest side is at least this (pixels),
# else the largest one.
VK_LARGE_MIN_SIDE = 1280
# Downloaded previews live under the media folder: <media>/tg/<channel id>/<message id>.jpg
TELEGRAM_MEDIA_SUBDIR = "tg"
TELEGRAM_PREVIEW_SUFFIX = ".jpg"
# A download is written under this added suffix and renamed when it is complete.
PARTIAL_FILE_SUFFIX = ".part"
# URL path at which the API serves the media folder.
MEDIA_URL_PREFIX = "/api/media"
# VK images are served by the API too, because some browsers block VK's image servers.
# A route under API_PREFIX downloads an image on its first request into
# <media>/vk/<item id>_<index>.jpg and serves it from there afterwards.
VK_IMAGE_ROUTE = "/vk-image"
VK_MEDIA_SUBDIR = "vk"
VK_IMAGE_SUFFIX = ".jpg"
# The large picture of the viewer: this route after the preview's route, and this addition to
# the file name: <media>/vk/<item id>_<index>_large.jpg
VK_LARGE_ROUTE = "/large"
VK_LARGE_FILE_MARK = "_large"
# Hosts an image link may point to (the host itself or a subdomain); others are refused.
# Video frames come from okcdn.ru, the CDN of VK's sister service Odnoklassniki.
VK_IMAGE_HOSTS = (
    "userapi.com",
    "vk.com",
    "vk.me",
    "vkuserphoto.ru",
    "vkuservideo.net",
    "mycdn.me",
    "okcdn.ru",
)
VK_IMAGE_TIMEOUT_SECONDS = 20.0
VK_IMAGE_MAX_BYTES = 10 * 1024 * 1024
# How long a browser may keep a served image without asking again (seconds).
VK_IMAGE_BROWSER_CACHE_SECONDS = 7 * 24 * 3600
# Default media folder: backend/data/media, the same for the API and the collector whatever
# their working folder is.
DEFAULT_MEDIA_DIR = Path(__file__).resolve().parent.parent / "data" / "media"

# Ad rules: (name, regular expression), tried in this order, without regard to case, with ^
# matching at the start of every line. Russian law requires a marking on ads: the word
# «Реклама», the advertiser and an erid token, so these catch the ads marked as the law says.
AD_RULES = (
    ("erid", r"\berid\b\s*[:=]?\s*[0-9a-z]{5,}"),
    ("ad marking line", r"^\W*реклама\s*[.,:|]"),
    ("ad hashtag", r"#(?:реклама|промо|ad|ads|sponsored|партн[её]рство)\b"),
    (
        "ad phrase",
        r"на\s+правах\s+рекламы"
        r"|партн[её]рск(?:ий|ая|ое)\s+(?:материал|пост|публикаци)"
        r"|рекламн(?:ый|ая|ое)\s+(?:пост|интеграци|публикаци)"
        r"|спонсор(?:ом)?\s+(?:поста|выпуска)",
    ),
)
# Latin letters that look like Cyrillic ones, and those Cyrillic letters, in the same order.
# Ads put them into Russian words ("Pеклама") to slip past filters; before the rules run,
# they are read as Cyrillic inside words that have Cyrillic letters.
AD_LOOKALIKE_LATIN = "AaBCcEeHKkMOoPpTXxYy"
AD_LOOKALIKE_CYRILLIC = "АаВСсЕеНКкМОоРрТХхУу"

# Lemmatization (pymorphy3) for word-based text matching.
# Shorter words are dropped: they are mostly prepositions and particles.
LEMMA_MIN_WORD_LENGTH = 2
# Distinct word forms whose lemma is kept in memory.
LEMMA_CACHE_SIZE = 100_000
# Pause after every API call, in seconds. A user token allows 3 calls per second;
# 0.4 s keeps the collector under that with a margin.
VK_REQUEST_PAUSE_SECONDS = 0.4
# How many times a call is repeated after the "too many requests per second" error.
VK_TOO_MANY_REQUESTS_RETRIES = 2
# Pause before such a repeat, in seconds.
VK_TOO_MANY_REQUESTS_PAUSE_SECONDS = 1.5
# VK error code: the token is invalid, expired or revoked. Collection cannot continue.
VK_ERROR_AUTH_FAILED = 5
# VK error code: more calls per second than allowed. The call is repeated.
VK_ERROR_TOO_MANY_REQUESTS = 6
# VK error code: the daily limit of a method is used up. The cycle stops until the next one.
VK_ERROR_RATE_LIMIT_REACHED = 29
# VK error code: a parameter is missing or invalid. groups.getById answers with it when the
# only community asked for does not exist.
VK_ERROR_INVALID_PARAMETER = 100
# Start of a community address that `vk-add` removes, so "https://vk.com/name", "vk.com/name"
# and "m.vk.ru/name" all become "name". Case-insensitive.
VK_ADDRESS_PREFIX_PATTERN = r"^(?:https?://)?(?:m\.)?vk\.(?:com|ru)/"
# How often the collector looks for sources that were switched on but never collected,
# in seconds. A newly picked community gets its posts within this time, not after a
# whole cycle.
VK_NEW_SOURCE_CHECK_SECONDS = 60
# Number of communities asked for in one groups.get call (the API maximum is 1000).
VK_GROUPS_PAGE_SIZE = 1000
# Number of posts asked for in one wall.get call (the API maximum is 100).
VK_WALL_PAGE_SIZE = 50
# Largest number of wall.get pages read for one community in one cycle while looking for
# the last stored post. A gap longer than PAGE_SIZE * MAX_PAGES posts is not closed.
VK_WALL_MAX_PAGES = 4
# wall.get filter: "owner" returns only posts made by the community itself.
VK_WALL_FILTER = "owner"
# Number of wall.get calls per day the collector should stay under. The documented
# limit could not be confirmed (reports say 2500 to 5000), so the lower value is used.
# The collector only warns when the estimate is higher; it does not block anything.
VK_WALL_DAILY_BUDGET = 2500
# Skip posts that VK marks as advertising.
VK_SKIP_ADS = True
# Address of a community that has a short name.
VK_COMMUNITY_URL_TEMPLATE = "https://vk.com/{handle}"
# Address of a community without a short name.
VK_COMMUNITY_ID_URL_TEMPLATE = "https://vk.com/club{group_id}"
# Address of a wall post; owner_id is negative for communities.
VK_POST_URL_TEMPLATE = "https://vk.com/wall{owner_id}_{post_id}"
# VK attachment types and the attachment type stored for each. A type that is not
# listed here is stored under its VK name.
VK_ATTACHMENT_TYPES = {
    "photo": "photo",
    "video": "video",
    "audio": "audio",
    "doc": "file",
    "poll": "poll",
    "link": "link",
}
# File extension of a VK document that is shown as a GIF instead of a file.
VK_GIF_EXTENSION = "gif"
# Text put between the own text of a repost and the text of the reposted original.
VK_REPOST_SEPARATOR = "\n\n"
