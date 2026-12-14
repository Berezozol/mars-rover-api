# HTTPie examples

Set the base URL once. No API key is needed: without one, requests are limited per IP.
An `api_key` that is not one of our keys (for example an api.nasa.gov key) is ignored.
To get a higher limit, see [API key](#api-key-optional) below.

```sh
BASE=https://your-host.example   # or http://127.0.0.1:8000 for a local server
```

## v1 (compatible with the old API)

```sh
http GET "$BASE/api/v1/rovers/curiosity/photos" sol==1000 camera==fhaz
http GET "$BASE/mars-photos/api/v1/rovers/curiosity/photos" sol==1000 camera==fhaz
http GET "$BASE/api/v1/rovers/perseverance/photos" earth_date==2021-06-01 page==2 per_page==10
http GET "$BASE/api/v1/rovers/perseverance/latest_photos"
http GET "$BASE/api/v1/manifests/opportunity"
```

## v2

```sh
http GET "$BASE/api/v2/rovers"
http GET "$BASE/api/v2/rovers/perseverance/photos" sol==100 per_page==50
http GET "$BASE/api/v2/rovers/perseverance/manifest"
http GET "$BASE/api/v2/rovers/perseverance/location" latest==true
http GET "$BASE/api/v2/rovers/perseverance/traverse"
http GET "$BASE/api/v2/rovers/ingenuity/flights"
http GET "$BASE/api/v2/rovers/perseverance/samples"
http GET "$BASE/api/v2/rovers/curiosity/radiation" sol_min==1600 sol_max==1700
http GET "$BASE/api/v2/rovers/curiosity/radiation/1649"
http GET "$BASE/api/v2/rovers/perseverance/weather" sol_min==100 sol_max==110
http GET "$BASE/api/v2/rovers/perseverance/weather/100"
http GET "$BASE/api/v2/rovers/perseverance/feed.xml"
```

## API key (optional)

A key raises the rate limit. It works only on servers where key sign-up is turned on (`404` otherwise).
Sign-up takes three steps: get a proof-of-work challenge, solve it, then send the request with the solution.
Each request needs its own challenge (valid 10 minutes, one request).

```sh
EMAIL=user@example.org   # the address the key link is sent to

# Step 1: the challenge
http -b GET "$BASE/api/v2/keys/challenge" > challenge.json

# Step 2: solve it and write the request body (Python one-liner, standard library)
python -c '
import hashlib, itertools, json, sys
c = json.load(sys.stdin)
ch, d = c["challenge"], c["difficulty"]
n = next(i for i in itertools.count()
         if int.from_bytes(hashlib.sha256(f"{ch}:{i}".encode("ascii")).digest(), "big") >> (256 - d) == 0)
print(json.dumps({"email": sys.argv[1], "pow": {"challenge": ch, "nonce": str(n)}}))
' "$EMAIL" < challenge.json > body.json

# Step 3: send the request
http POST "$BASE/api/v2/keys/requests" Content-Type:application/json < body.json
# 202 {"status": "accepted", "mail_delayed": false}
```

The same three steps in one script, for PowerShell or any setup without a shell:
[request_key.py](request_key.py), run as `python examples/request_key.py "$BASE" user@example.org` from the repository root.

The answer is the same for any valid address, so it does not show whether the address is known.
The key is shown once, on the confirmation page, after you open the link from the email.
Limits and errors (`429` with `Retry-After`, `400 invalid_challenge`, `503 mail_unavailable`) are the same as in
[curl.md](curl.md#api-key-optional): take a new challenge after `400`.
Send it in the `X-Api-Key` header (or the `api_key` parameter; the header wins if both are present):

```sh
KEY=si_EXAMPLEEXAMPLEEXAMPLEEXAMPLE0000   # your key

http GET "$BASE/api/v2/account" "X-Api-Key:$KEY"
http GET "$BASE/api/v2/rovers/perseverance/photos" sol==100 "X-Api-Key:$KEY"
```

## Reference

```sh
http GET "$BASE/openapi.json"
http GET "$BASE/llms.txt"
```

Images courtesy of NASA/JPL-Caltech and instrument partners; keep each photo's `credit` field.
