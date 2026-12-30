import pytest

from app import db
from app.rotation import Rotation


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def play(clock):
    rotation = Rotation(clock)

    def run(n, seconds=180):
        items = []
        for _ in range(n):
            item = rotation.next_item()
            if item:
                rotation.started(item)
            items.append(item)
            clock.t += seconds
        return items

    return run


def enqueue(track_id):
    with db.connect() as con:
        con.execute("INSERT INTO queue (track_id) VALUES (?)", (track_id,))


def test_empty_pool_yields_nothing(play):
    assert play(1) == [None]


def test_no_quick_repeats_and_everything_gets_played(play, add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=0)
    for _ in range(10):
        add_track()
    order = [i.track_id for i in play(200)]
    for i in range(len(order) - 5):
        assert len(set(order[i : i + 5])) == 5
    assert len(set(order)) == 10


def test_disabled_tracks_stay_out(play, add_track):
    add_track(enabled=0)
    keep = add_track()
    assert {i.track_id for i in play(5)} == {keep}


def test_same_artist_not_twice_in_a_row(play, add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=0)
    for artist in "AAABBB":
        add_track(artist=artist)
    first, second = play(2)
    assert first.artist != second.artist


def test_jingle_after_every_n_songs(play, add_track, configure):
    configure(jingle_every_songs=3, ads_every_minutes=0)
    for _ in range(6):
        add_track()
    add_track("jingle")
    assert [i.kind[0] for i in play(8)] == list("mmmjmmmj")


def test_ad_block_by_time_with_alternating_spots(play, add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=10, ads_per_block=2)
    for _ in range(6):
        add_track()
    ads = [add_track("ad") for _ in range(4)]
    items = play(20)
    kinds = "".join(i.kind[0] for i in items)
    assert kinds.startswith("mmmmaammaa"), kinds
    played = [i.track_id for i in items if i.kind == "ad"]
    assert set(played[:4]) == set(ads)


def test_requested_spot_beats_everything_requested_song_waits_for_ads(play, add_track, configure, clock):
    configure(jingle_every_songs=0, ads_every_minutes=10, ads_per_block=1)
    add_track()
    song, ad, spot = add_track(title="Wunsch"), add_track("ad"), add_track("jingle", enabled=0)
    play(1)
    clock.t += 3600
    enqueue(spot)
    enqueue(song)
    assert [i.track_id for i in play(3)] == [spot, ad, song]
