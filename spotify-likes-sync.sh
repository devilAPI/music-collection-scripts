#!/usr/bin/env bash
set -euo pipefail

# Script-Ordner finden (egal von wo du es startest)
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# .env laden, falls vorhanden
if [[ -f "$SCRIPT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$SCRIPT_DIR/.env"
  set +a
else
  echo "Fehler: $SCRIPT_DIR/.env nicht gefunden"
  exit 1
fi

# ====== Konfiguration (als ENV setzen, siehe unten) ======
: "${SPOTIFY_CLIENT_ID:?}"
: "${SPOTIFY_CLIENT_SECRET:?}"
: "${SPOTIFY_REFRESH_TOKEN:?}"

PLAYLIST_NAME="${SPOTIFY_PLAYLIST_NAME:-Liked Songs (Mirror)}"

LIKED_TSV="$(mktemp)"
trap 'rm -f "$LIKED_TSV"' EXIT

api() {
  curl -sS -H "Authorization: Bearer $ACCESS_TOKEN" -H "Content-Type: application/json" "$@"
}

# 1) Access Token per Refresh holen
TOKEN_JSON="$(curl -sS -X POST https://accounts.spotify.com/api/token \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=refresh_token&refresh_token=$SPOTIFY_REFRESH_TOKEN&client_id=$SPOTIFY_CLIENT_ID&client_secret=$SPOTIFY_CLIENT_SECRET")"

ACCESS_TOKEN="$(jq -r '.access_token // empty' <<<"$TOKEN_JSON")"
if [[ -z "$ACCESS_TOKEN" ]]; then
  echo "Konnte access_token nicht holen. Antwort:"
  echo "$TOKEN_JSON" | jq .
  exit 1
fi

# 2) User-ID holen
ME_JSON="$(api https://api.spotify.com/v1/me)"
USER_ID="$(jq -r '.id' <<<"$ME_JSON")"

# 3) Playlist finden oder erstellen
#    (wir suchen in deinen Playlists nach dem Namen; bei vielen Playlists wird gepaged)
PLAYLIST_ID=""
NEXT="https://api.spotify.com/v1/me/playlists?limit=50"
while [[ -n "$NEXT" && "$NEXT" != "null" ]]; do
  PAGE="$(api "$NEXT")"
  PLAYLIST_ID="$(jq -r --arg name "$PLAYLIST_NAME" '.items[] | select(.name==$name) | .id' <<<"$PAGE" | head -n1 || true)"
  [[ -n "$PLAYLIST_ID" ]] && break
  NEXT="$(jq -r '.next' <<<"$PAGE")"
done

if [[ -z "$PLAYLIST_ID" ]]; then
  CREATE_JSON="$(api -X POST "https://api.spotify.com/v1/users/$USER_ID/playlists" \
    -d "$(jq -n --arg name "$PLAYLIST_NAME" --argjson pub "$PLAYLIST_PUBLIC" '{name:$name, public:$pub}')")"
  PLAYLIST_ID="$(jq -r '.id' <<<"$CREATE_JSON")"
  echo "Playlist erstellt: $PLAYLIST_ID"
else
  echo "Playlist gefunden: $PLAYLIST_ID"
fi

# 4) Alle Liked Songs (URIs) holen
LIKED_URIS=()
declare -A LIKED_NAMES=()
NEXT="https://api.spotify.com/v1/me/tracks?limit=50"
while [[ -n "$NEXT" && "$NEXT" != "null" ]]; do
  PAGE="$(api "$NEXT")"
  while IFS=$'\t' read -r u name tid title artists dur_s; do
    [[ "$u" == "null" || -z "$u" ]] && continue
    LIKED_URIS+=("$u")
    LIKED_NAMES["$u"]="$name"
    if [[ "$u" == spotify:track:* && -n "$tid" && "$tid" != "null" ]]; then
      printf '%s\t%s\t%s\t%s\n' "$tid" "$title" "$artists" "$dur_s" >> "$LIKED_TSV"
    fi
  done < <(jq -r '.items[].track | select(. != null) | [.uri, ((.artists | map(.name) | join(", ")) + " - " + .name), .id, (.name | gsub("\t"; " ")), (.artists | map(.name | gsub("\t"; " ")) | join(", ")), ((.duration_ms // 0) / 1000 | floor)] | @tsv' <<<"$PAGE")
  NEXT="$(jq -r '.next' <<<"$PAGE")"
done

TOTAL="${#LIKED_URIS[@]}"
echo "Liked Songs: $TOTAL"

# 5) Playlist spiegeln:
#    - Replace mit ersten 100
#    - Add restliche in 100er batches
to_json_array() { printf '%s\n' "$@" | jq -R . | jq -s .; }

if [[ "$TOTAL" -eq 0 ]]; then
  # Playlist leeren
  api -X PUT "https://api.spotify.com/v1/playlists/$PLAYLIST_ID/tracks" \
    -d '{"uris":[]}' >/dev/null
  echo "Playlist geleert (keine Liked Songs)."
  exit 0
fi

FIRST=("${LIKED_URIS[@]:0:100}")
FIRST_JSON="$(to_json_array "${FIRST[@]}")"

api -X PUT "https://api.spotify.com/v1/playlists/$PLAYLIST_ID/tracks" \
  -d "$(jq -n --argjson uris "$FIRST_JSON" '{uris:$uris}')" >/dev/null
echo "Replace: ${#FIRST[@]}"

# Rest adden
i=100
while [[ $i -lt $TOTAL ]]; do
  BATCH=("${LIKED_URIS[@]:i:100}")
  BATCH_JSON="$(to_json_array "${BATCH[@]}")"
  api -X POST "https://api.spotify.com/v1/playlists/$PLAYLIST_ID/tracks" \
    -d "$(jq -n --argjson uris "$BATCH_JSON" '{uris:$uris}')" >/dev/null
  echo "Add: ${#BATCH[@]}"
  i=$((i+100))
done

echo "Fertig. Playlist: https://open.spotify.com/playlist/$PLAYLIST_ID"
# 6) Download
#    Jeder Track einzeln, damit grosse Playlists kein Problem sind.
#    Erledigte Track-IDs stehen im Archiv und werden beim naechsten Lauf uebersprungen.
#    Was nicht geladen werden konnte, steht danach in failed.log (wird pro Lauf neu geschrieben).
DOWNLOADER="${SPOTIFY_DOWNLOADER:-sunnify}"

case "$DOWNLOADER" in
  sunnify)
    OUT_DIR="$OUTPUT_FOLDER/Spotify/opus"
    ;;
  soulseek|sldl|slsk-batchdl)
    if [[ -n "${SPOTIFY_SOULSEEK_DIR:-}" ]]; then
      OUT_DIR="$SPOTIFY_SOULSEEK_DIR"
    elif [[ -d "$OUTPUT_FOLDER/Spotify/flac/$PLAYLIST_NAME" ]]; then
      # Reuse an existing lossless Spotify library instead of creating another folder.
      OUT_DIR="$OUTPUT_FOLDER/Spotify/flac/$PLAYLIST_NAME"
    else
      OUT_DIR="$OUTPUT_FOLDER/Spotify/soulseek"
    fi
    ;;
  *)
    echo "Unbekannter SPOTIFY_DOWNLOADER: $DOWNLOADER (erlaubt: sunnify, soulseek)" >&2
    exit 1
    ;;
esac

ARCHIVE="$OUT_DIR/spotify_likes.archive"
FAILED_LOG="$OUT_DIR/failed.log"
mkdir -p "$OUT_DIR"
touch "$ARCHIVE"
: > "$FAILED_LOG"

LIKED_TSV_OUT="$OUT_DIR/spotify_likes_tracks.tsv"
cp "$LIKED_TSV" "$LIKED_TSV_OUT"

# Automatisch bestehende Musikbibliothek matchen und vorhandene Tracks ins Archiv
# eintragen, damit sie nicht erneut geladen werden.
# SPOTIFY_MATCH_LIBRARY: auto|true|false (auto = true fuer soulseek, false fuer sunnify)
MATCH_LIBRARY="${SPOTIFY_MATCH_LIBRARY:-auto}"
if [[ "$MATCH_LIBRARY" == "auto" ]]; then
  if [[ "$DOWNLOADER" == "sunnify" ]]; then
    MATCH_LIBRARY="false"
  else
    MATCH_LIBRARY="true"
  fi
fi
MATCH_RAN=false
if [[ "$MATCH_LIBRARY" == "true" ]]; then
  MATCH_DIR="${SPOTIFY_MATCH_LIBRARY_DIR:-$OUTPUT_FOLDER}"
  if [[ -d "$MATCH_DIR" ]]; then
    echo "Durchsuche bestehende Musikbibliothek: $MATCH_DIR"
    match_args=(
      --tracks "$LIKED_TSV_OUT"
      --archive "$ARCHIVE"
      --library "$MATCH_DIR"
      --duration-tol "${SPOTIFY_MATCH_DURATION_TOL:-10}"
      --report "$OUT_DIR/library_match_report.tsv"
    )
    if [[ "${SPOTIFY_MATCH_ALLOW_LOSSY:-false}" == "true" ]]; then
      match_args+=(--allow-lossy)
    fi
    python3 "$SCRIPT_DIR/match_library.py" "${match_args[@]}"
    MATCH_RAN=true
  else
    echo "Hinweis: Match-Ordner nicht gefunden: $MATCH_DIR"
  fi
fi

trap 'echo "Abgebrochen."; exit 130' INT

echo "Starte Download (Downloader: $DOWNLOADER)..."

FAILED=0
SKIPPED_EXISTING=0
SKIPPED_ARCHIVE=0
n=0
for u in "${LIKED_URIS[@]}"; do
  n=$((n+1))
  # lokale Dateien (spotify:local:...) haben keine Track-Seite
  [[ "$u" == spotify:track:* ]] || continue
  id="${u##*:}"
  if grep -qxF "$id" "$ARCHIVE"; then
    SKIPPED_ARCHIVE=$((SKIPPED_ARCHIVE+1))
    continue
  fi

  name="${LIKED_NAMES[$u]:-$id}"
  url="https://open.spotify.com/track/$id"
  echo "[$n/$TOTAL] $name"

  if [[ "$DOWNLOADER" == "sunnify" ]]; then
    if out="$("$SCRIPT_DIR/sunnify-opus.py" download "$url" -o "$OUT_DIR" -f opus -q 320 2>&1)"; then
      echo "$id" >> "$ARCHIVE"
    else
      FAILED=$((FAILED+1))
      # Grund: Sunnifys Fehlerzeile, sonst die letzte Ausgabezeile vor der Zusammenfassung
      reason="$(grep -m1 -e '^error:' -e '✗' <<<"$out" || grep -v -e '^»' -e '^done:' -e '^ *hint:' <<<"$out" | tail -n1 || true)"
      echo "  ✗ $reason"
      printf '%s\t%s\t%s\t%s\n' "$(date '+%F %T')" "$name" "$url" "$reason" >> "$FAILED_LOG"
    fi
  else
    # Soulseek via slsk-batchdl (sldl). Picks up already downloaded music by scanning OUTPUT_FOLDER.
    : "${SLSKD_USER:?Set SLSKD_USER in .env for soulseek downloads}"
    : "${SLSKD_PASS:?Set SLSKD_PASS in .env for soulseek downloads}"

    SLDL_BIN="${SLSKD_BIN:-}"
    if [[ -z "$SLDL_BIN" ]]; then
      if command -v sldl >/dev/null 2>&1; then
        SLDL_BIN="sldl"
      elif command -v sockseek >/dev/null 2>&1; then
        SLDL_BIN="sockseek"
      elif command -v slsk-batchdl >/dev/null 2>&1; then
        SLDL_BIN="slsk-batchdl"
      else
        echo "Fehler: sldl/slsk-batchdl nicht gefunden. Installiere slsk-batchdl oder setze SLSKD_BIN." >&2
        exit 1
      fi
    fi

    sldl_args=(
      "$url"
      --path "$OUT_DIR"
      --user "$SLSKD_USER"
      --pass "$SLSKD_PASS"
      # Soft preference: prefer lossless when available, still allow lossy fallback.
      --pref-format "${SLSKD_PREF_FORMAT:-flac,wav,alac,aiff}"
      --skip-existing
    )

    # Scan existing library so already-downloaded music is picked up (avoids re-downloading).
    # When match_library.py already ran, skip this implicit fallback: it would also match
    # old lossy files and block upgrading them to lossless. An explicitly configured
    # SLSKD_SKIP_MUSIC_DIR is still honored.
    SLSKD_SKIP_MUSIC_DIR="${SLSKD_SKIP_MUSIC_DIR:-}"
    if [[ "$MATCH_RAN" == "false" && -z "$SLSKD_SKIP_MUSIC_DIR" ]]; then
      SLSKD_SKIP_MUSIC_DIR="$OUTPUT_FOLDER"
    fi
    if [[ "$SLSKD_SKIP_MUSIC_DIR" != "none" && -n "$SLSKD_SKIP_MUSIC_DIR" && -d "$SLSKD_SKIP_MUSIC_DIR" ]]; then
      sldl_args+=(--skip-music-dir "$SLSKD_SKIP_MUSIC_DIR" --skip-mode-music-dir name)
    fi

    # Pass Spotify creds through when available (helps sldl resolve metadata/private items)
    [[ -n "${SPOTIFY_CLIENT_ID:-}" ]] && sldl_args+=(--spotify-id "$SPOTIFY_CLIENT_ID")
    [[ -n "${SPOTIFY_CLIENT_SECRET:-}" ]] && sldl_args+=(--spotify-secret "$SPOTIFY_CLIENT_SECRET")
    [[ -n "${SPOTIFY_REFRESH_TOKEN:-}" ]] && sldl_args+=(--spotify-refresh "$SPOTIFY_REFRESH_TOKEN")

    # Optional extra args (space-separated), e.g. SLSKD_EXTRA_ARGS="--min-bitrate 320"
    if [[ -n "${SLSKD_EXTRA_ARGS:-}" ]]; then
      # shellcheck disable=SC2206
      extra_args=($SLSKD_EXTRA_ARGS)
      sldl_args+=("${extra_args[@]}")
    fi

    if out="$("$SLDL_BIN" "${sldl_args[@]}" 2>&1)"; then
      echo "$id" >> "$ARCHIVE"
      if grep -qiE 'already exists|skipping|Skipped|In library' <<<"$out"; then
        SKIPPED_EXISTING=$((SKIPPED_EXISTING+1))
      fi
    else
      FAILED=$((FAILED+1))
      reason="$(grep -m1 -iE 'error|failed|not found|no results' <<<"$out" | tail -n1 || true)"
      [[ -z "$reason" ]] && reason="$(tail -n1 <<<"$out" || true)"
      echo "  ✗ $reason"
      printf '%s\t%s\t%s\t%s\n' "$(date '+%F %T')" "$name" "$url" "$reason" >> "$FAILED_LOG"
    fi
  fi
done

echo "Download fertig. Fehlgeschlagen: $FAILED"
echo "Uebersprungen (bereits im Archiv/in Bibliothek): $SKIPPED_ARCHIVE"
if [[ "$DOWNLOADER" != "sunnify" ]]; then
  echo "Davon als bereits vorhanden erkannt (via sldl Musik-Ordner-Scan): $SKIPPED_EXISTING"
fi
[[ "$FAILED" -gt 0 ]] && echo "Details: $FAILED_LOG"
exit 0
