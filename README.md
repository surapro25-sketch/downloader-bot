# Telegram Inline Movie & Episode Bot

Telegram-native inline search bot for movie and TV metadata, with authorized video delivery using Telegram's cached `file_id`.

## Features
- Inline search: `@YourBotUsername Dune`
- Search movies and TV series by common title.
- Episode lookup: `@YourBotUsername The Bear S01E02`
- Movie and episode posters, release year, synopsis, and season/episode details from TMDB.
- Admin-only cataloguing of media files you own or are licensed to distribute.
- When a catalogued video is available, inline results return the Telegram video directly; otherwise they show metadata and explain that no authorized file is available.

## Important media rule
This project does not scrape streaming sites, bypass paywalls/DRM, or download copyrighted movies without permission. Add only public-domain, self-created, or licensed media. TMDB supplies metadata and posters, not movie files.

## Deploy on Render
1. Create a Telegram bot with [@BotFather](https://t.me/BotFather).
2. Get a TMDB API key from [the TMDB developer portal](https://www.themoviedb.org/settings/api).
3. Connect this GitHub repository to Render as a Blueprint.
4. Set these environment variables:
   - `TELEGRAM_BOT_TOKEN`: BotFather token.
   - `TMDB_API_KEY`: TMDB API key.
   - `ADMIN_USER_ID`: your numeric Telegram user ID.
   - `BOT_USERNAME`: bot username without @.
   - `TELEGRAM_WEBHOOK_SECRET`: Render generates this automatically.
5. Deploy. The app registers its Telegram webhook at startup.

## Enable inline mode
In Telegram, open [@BotFather](https://t.me/BotFather), choose your bot, use `/setinline`, and set a placeholder such as `Search movies and episodes`. This is required for `@BotUsername query` to work.

## Add authorized videos to the catalogue
Send the video to your bot as an admin, with one of these captions:

- Movie: `/addfile movie:550` (TMDB ID 550)
- TV episode: `/addfile tv:1399 S01E02`

Alternatively, reply to a video already sent to the bot with the matching command. The bot stores Telegram's `file_id`, not a second copy of the video.

To find a TMDB ID, open the title on TMDB; the numeric part of its URL is the ID. For a TV episode, use the series' TMDB ID and exact season/episode number.

## Try it
In any Telegram chat, type:
- `@YourBotUsername Interstellar`
- `@YourBotUsername Breaking Bad`
- `@YourBotUsername Breaking Bad S01E01`

Choose a result to send the metadata card or an authorized catalogued video into the chat.

## Storage and limitations
- The current Render free service has ephemeral local storage and can sleep when idle. The SQLite media catalogue can be lost when the service is recreated. For durable production use, attach a persistent disk or move the catalogue to Cloudflare D1.
- Telegram inline video results require a Telegram video `file_id` already stored by the bot. Arbitrary third-party stream URLs are not treated as authorized files.
- TMDB attribution and API terms apply.
