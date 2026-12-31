import pytest

from app import db, lineup
from app.rotation import Rotation, get_item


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


def play_first(track_id):
    with db.connect() as con:
        lineup.add(con, track_id, None, first=True)


def titles(items):
    return [i.title for i in items]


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


@pytest.mark.parametrize("n", [2, 3, 7])
def test_spots_are_random_but_equally_often(play, add_track, configure, n):
    configure(jingle_every_songs=1, ads_every_minutes=10, ads_per_block=2)
    for _ in range(4):
        add_track()
    for _ in range(n):
        add_track("jingle")
        add_track("ad")
    items = play(700)
    for kind in ("jingle", "ad"):
        ids = [i.track_id for i in items if i.kind == kind]
        counts = [ids.count(i) for i in set(ids)]
        assert len(counts) == n and max(counts) - min(counts) <= 2, counts
        assert all(a != b for a, b in zip(ids, ids[1:], strict=False))
        if n > 3:
            rounds = {tuple(ids[i : i + n]) for i in range(0, len(ids) - n, n)}
            assert len(rounds) > 5  # nicht immer dieselbe Reihenfolge


def test_spot_played_by_hand_is_not_repeated_right_after(add_track, configure, clock):
    configure(jingle_every_songs=1, ads_every_minutes=0)
    add_track()
    jingles = [add_track("jingle") for _ in range(3)]
    for _ in range(30):
        rotation = Rotation(clock)
        rotation.started(get_item(jingles[0]))
        clock.t += 1
        rotation.started(rotation.next_item())
        clock.t += 1
        assert rotation.next_item().track_id != jingles[0]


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


def test_play_next_comes_before_due_ads_jingles_and_the_queue(play, add_track, configure, clock):
    configure(jingle_every_songs=1, ads_every_minutes=10, ads_per_block=1)
    add_track(title="Pool")
    add_track("ad", title="Werbung")
    add_track("jingle", title="Ansage")
    waiting, wish, later = (add_track(title=t, enabled=0) for t in ("Wartet", "Wunsch", "Danach gewählt"))
    play(1)
    clock.t += 3600
    enqueue(waiting)
    play_first(wish)
    play_first(later)
    assert titles(play(5)) == ["Danach gewählt", "Wunsch", "Werbung", "Ansage", "Wartet"]


def test_play_next_moves_a_waiting_song_and_replaces_the_random_choice(play, add_track, configure):
    configure(jingle_every_songs=1, ads_every_minutes=0)
    add_track(title="Pool")
    add_track("jingle", title="Ansage")
    a, b = add_track(title="A", enabled=0), add_track(title="B", enabled=0)
    assert titles(play(2)) == ["Pool", "Ansage"]  # hinter der Ansage steht schon ein Zufallstitel bereit
    enqueue(a)
    enqueue(b)
    play_first(b)
    assert titles(play(3)) == ["B", "Ansage", "A"]
    with db.connect() as con:
        assert con.execute("SELECT count(*) FROM queue").fetchone()[0] == 0


def test_waiting_song_can_be_overtaken_while_the_jingle_plays(play, add_track, configure):
    configure(jingle_every_songs=1, ads_every_minutes=0)
    add_track(title="Pool")
    add_track("jingle", title="Ansage")
    a, b = add_track(title="A", enabled=0), add_track(title="B", enabled=0)
    play(1)
    enqueue(a)
    assert titles(play(1)) == ["Ansage"]
    play_first(b)
    assert titles(play(3)) == ["B", "Ansage", "A"]


def test_announcement_on_air_keeps_its_song(play, add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=0)
    song, wish = add_track(title="Lied"), add_track(title="Wunsch", enabled=0)
    spot = add_track("jingle", title="Intro", enabled=0)
    with db.connect() as con:
        con.execute("INSERT INTO schedules (track_id, rule, before_id) VALUES (?, 'before', ?)", (spot, song))
    assert titles(play(1)) == ["Intro"]
    play_first(wish)
    assert titles(play(2)) == ["Lied", "Wunsch"]


def test_running_ad_block_finishes_first(play, add_track, configure, clock):
    configure(jingle_every_songs=0, ads_every_minutes=10, ads_per_block=2)
    add_track(title="Pool")
    add_track("ad"), add_track("ad")
    wish = add_track(title="Wunsch", enabled=0)
    play(1)
    clock.t += 3600
    assert play(1)[0].kind == "ad"
    play_first(wish)
    ad, song = play(2)
    assert (ad.kind, song.title) == ("ad", "Wunsch")


def test_spots_after_the_current_title_keep_their_order(play, add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=0)
    enqueue(add_track(title="Wartet"))
    play_first(add_track(title="Wunsch"))
    for title in ("Eins", "Zwei"):
        play_first(add_track("jingle", title=title))
    assert titles(play(4)) == ["Eins", "Zwei", "Wunsch", "Wartet"]
