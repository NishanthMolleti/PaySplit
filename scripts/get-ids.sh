#!/usr/bin/env bash
# Fetch your Splitwise user ID, groups and friends, and print a ready-to-copy
# Targets dictionary for the "Split Payment" shortcut.
#
# Usage:
#   ./scripts/get-ids.sh                 # prompts for the key (hidden)
#   SPLITWISE_API_KEY=... ./scripts/get-ids.sh
#
# SPLITWISE_API_BASE overrides the API URL (used by the tests). The key is sent
# there, so only point it at a server you trust.
#
# Exit codes: 1 setup problem, 2 key rejected, 3 network failure,
#             4 unexpected response.
set -euo pipefail

API="${SPLITWISE_API_BASE:-https://secure.splitwise.com/api/v3.0}"
API="${API%/}"

for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "$tool is required (brew install $tool)" >&2; exit 1; }
done

KEY="${SPLITWISE_API_KEY:-}"
unset SPLITWISE_API_KEY   # keep the key out of the environment of curl and jq
if [[ -z "$KEY" ]]; then
  read -rsp "Paste Splitwise API key: " KEY || true
  echo
fi
KEY="${KEY//[[:space:]]/}"
[[ -n "$KEY" ]] || { echo "No API key given." >&2; exit 1; }
# The key goes into a quoted curl config line, so refuse anything that could escape it.
case "$KEY" in
  *[!A-Za-z0-9._~+/=-]*) echo "That API key contains unexpected characters. Copy it again." >&2; exit 1 ;;
esac

# call ENDPOINT FIELD: print the JSON body, which must contain FIELD.
call() {
  local out status rc=0
  # The header is passed on stdin so the key never shows up in the process list.
  out=$(printf 'header = "Authorization: Bearer %s"\n' "$KEY" |
    curl -sS --connect-timeout 10 --max-time 60 -K - -w '%{http_code}' "$API/$1") || rc=$?
  if [[ $rc -ne 0 ]]; then
    echo "Network failure: could not reach Splitwise for $1 (curl error $rc). Check your connection." >&2
    exit 3
  fi
  status="${out:$((${#out} - 3))}"
  out="${out%???}"
  case "$status" in
    200) ;;
    401) echo "Authentication failed (HTTP 401): Splitwise rejected the API key." >&2; exit 2 ;;
    *)   echo "Splitwise returned HTTP $status for $1. Try again later." >&2; exit 4 ;;
  esac
  if ! printf '%s' "$out" | jq -e --arg f "$2" '.[$f] != null' >/dev/null 2>&1; then
    echo "Unexpected response from Splitwise for $1." >&2
    exit 4
  fi
  printf '%s\n' "$out"
}

me=$(call get_current_user user)
groups=$(call get_groups groups)
friends=$(call get_friends friends)

JQ_LIB='
  def clean: (. // "") | gsub("\\s+"; " ") | sub("^ "; "") | sub(" $"; "");
  def full_name: "\(.first_name | clean) \(.last_name | clean)" | clean;
  def or_unnamed: if . == "" then "(no name)" else . end;
'

echo
echo "== You =="
printf '%s' "$me" | jq -r "$JQ_LIB"'.user | "\(full_name | or_unnamed)  id=\(.id)"'

echo
echo "== Groups =="
printf '%s' "$groups" | jq -r "$JQ_LIB"'
  .groups[] | select(.id != 0) | "\(.name | clean | or_unnamed)  id=\(.id)"'

echo
echo "== Friends =="
printf '%s' "$friends" | jq -r "$JQ_LIB"'.friends[] | "\(full_name | or_unnamed)  id=\(.id)"'

# Every target needs its own key: two entries with the same key would silently
# collapse into one and send expenses to the wrong person. Names that differ
# only in case count as the same, since they are too easy to mix up in a list.
targets=$(printf '%s\n%s\n' "$groups" "$friends" | jq -nc "$JQ_LIB"'
  def fold: ascii_downcase;
  def counts(f): reduce (.[] | f | fold) as $k ({}; .[$k] += 1);
  # The API could repeat a record; the same id is the same target.
  def distinct_ids:
    reduce .[] as $x ({seen: {}, out: []};
      if .seen["\($x.id)"] then . else .seen["\($x.id)"] = true | .out += [$x] end) | .out;
  def entry($icon; $type; $name; $id):
    { key: "\($icon) \(if $name == "" then "Unnamed (#\($id))" else $name end)",
      value: { type: $type, id: $id } };
  # Append the id to clashing keys, repeating in case the result matches a real name.
  def make_unique:
    counts(.key) as $c
    | if any(.[]; $c[.key | fold] > 1)
      then map(if $c[.key | fold] > 1 then .key += " (#\(.value.id))" else . end) | make_unique
      else . end;

  (input.groups  | map(select(.id != 0)) | distinct_ids) as $g
  | (input.friends | distinct_ids) as $f
  | ($f | counts(.first_name | clean)) as $firsts
  | ( [ $g[] | entry("🏠"; "group"; .name | clean; .id) ]
    + [ $f[] | (.first_name | clean) as $first
        | entry("👤"; "friend";
                if $first != "" and $firsts[$first | fold] == 1 then $first else full_name end;
                .id) ] )
  | make_unique
  | from_entries')

echo
echo "== Targets dictionary (paste this one line into the shortcut) =="
printf '%s\n' "$targets"

echo
echo "YOUR_ID = $(printf '%s' "$me" | jq -r '.user.id')"
