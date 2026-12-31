"""Exercise the real preview/approval boundary with controlled synthetic test templates."""

from PIL import Image


def submit_checked(flow, group, **options):
    review = flow.submit(group, **options)
    assert review["state"] == "reference_review", review["state"]
    ids = []
    for item in review["reference_reviews"]:
        with Image.open(item["preview"]) as image:
            assert list(image.size) == item["preview_size"]
            image.verify()
        ids.append(item["review_id"])
    assert ids
    return flow.submit(group, approve_reference=ids, **options)
