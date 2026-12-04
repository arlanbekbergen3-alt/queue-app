import json

import pytest


@pytest.mark.asyncio
async def test_the_manifest_names_the_app_and_points_at_icons_that_exist(client):
    response = await client.get("/manifest.webmanifest")
    manifest = json.loads(response.content)

    assert response.headers["content-type"].startswith("application/manifest+json")
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"
    sizes = {(i["sizes"], i["purpose"]) for i in manifest["icons"]}
    assert {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= sizes
    for item in manifest["icons"]:
        icon = await client.get(item["src"])
        assert icon.status_code == 200, item["src"]
        assert icon.headers["content-type"] == item["type"]


@pytest.mark.asyncio
async def test_the_service_worker_is_served_from_the_root_and_never_cached_for_long(client):
    response = await client.get("/sw.js")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/javascript")
    assert response.headers["cache-control"] == "no-cache"
    assert "/api/" not in response.text.split("self.addEventListener", 1)[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["missing.png", "..%2Fmain.py", "icon.SVG"])
async def test_only_known_icons_are_served(client, name):
    response = await client.get(f"/icons/{name}")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_the_student_page_links_the_manifest(client):
    page = (await client.get("/")).text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert '<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">' in page
