# Live freshness checks

A grower opens the camera inside Greeni, and buyers see that photo with the time it was taken, an AI's opinion of how
fresh it looks, and what the grower says about picking and storage.

## What each part is worth

| Shown to buyers | Where it comes from | Can it be wrong? |
|---|---|---|
| Time of the photo | The server's clock when the photo arrives, at most 3 minutes after the camera opened | Not by the grower |
| Looks fresh / Judge from the photo / May be past its best | An AI on our server | Yes, see below |
| When picked, how kept | The grower's word, labelled that way | Yes |
| Temperature, scent, pesticides | Not shown: a photo cannot tell | |

Bad results are shown as well as good ones. A check is shown for 12 hours, and ends early if the flower is renamed or
picked again. The order keeps the check the buyer saw, so support can compare it when someone complains.

## Guards against cheating

- The page opens the camera itself; there is no gallery button.
- One-time code per check: 3 minutes, one listing, one grower, used once even if sent twice.
- Two frames are taken 0.7 seconds apart. Identical frames (a still file, not a camera) are refused.
- A photo nearly identical to one from the grower's last 30 days is refused.
- Too dark, too bright, blurred, or not flowers or produce: refused, with what to do.
- At most 6 saved checks a day per flower, so nobody retakes until it says fresh.

**Not prevented:** pointing the camera at another picture or screen, or a skilled person sending made-up frames to the
server. The rider's check at pickup, buyer reviews and complaints remain the real safeguard.

## The AI

OpenAI CLIP ViT-B/32 (image half, 8-bit) from Hugging Face, `Xenova/clip-vit-base-patch32`, MIT licence, pinned by
SHA-256. No freshness model for flowers was found there, so a small layer (`app/vision_head.json`) was trained on:

- 89 openly licensed Wikimedia Commons photos, labelled by eye: 49 fresh, 40 wilted or dried (`freshness-photos.csv`);
- 597 fruit and vegetable photos from `Project-AgML/fresh_rotten_fruit_classification` (CC BY 4.0) and
  `Densu341/Fresh-rotten-fruit` (OpenRAIL).

It runs on Greeni's server: about 140 MB of memory. Photos are not sent to any AI company.

### Measured, December 2026

Flowers, each scored by a version not trained on it (5-fold; whole photo only, without the per-quarter check):

| Photo | Looks fresh | Can't tell | Past its best |
|---|---|---|---|
| Fresh (49) | 34 | 14 | 1 |
| Wilted or dried (40) | 0 | 14 | 26 |

- 36 photos of jasmine, marigold, garlands and market baskets in India, never used in training and presumed fresh:
  24 fresh, 12 can't tell, 0 past its best. The rule that "fresh" needs a clearly floral photo was tightened after
  one photo of dancers in orange saris passed.
- One wilted quarter pasted into a fresh photo: noticed about half the time (4% false alarms).

### Limits

- These are small sets, and the cut-offs were chosen on them. Expect real results to be somewhat worse.
- Few of the wilted photos are Indian flowers: wilted jasmine, crossandra or tuberose are untested.
- Early wilting (a few hours) is subtler than most of the wilted photos. "Looks fresh" means "no visible wilting".
- Pooja leaves get no opinion (no labelled photos). They must still look like plants.
- Fruit and vegetables have an opinion ready for when those categories open; test it on real listings first.

Best next step: collect real growers' checks together with buyer freshness reviews, then retrain and measure again.

## Settings

- `FRESHNESS_AI=false` turns the opinion off; photos are still stamped and shown.
- `MODEL_DIR` is where the model is kept (default `instance/models`). `flask init-db` and `flask seed-demo` fetch it.
  If it is missing, the admin page warns and checks carry on without an opinion.
- One gunicorn worker uses about 225 MB with the model. Two workers do not fit safely in 512 MB.
