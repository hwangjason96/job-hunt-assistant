import pytest

from app import config, scoring

CFG = config.scoring()
NYC = {"value": "NYC", "rank": 0, "lat": 40.7128, "lon": -74.0060}
LA = {"value": "LA", "rank": 1, "lat": 34.0522, "lon": -118.2437}


def test_rank_points_step_and_floor():
    assert [scoring.rank_points(i, CFG) for i in (0, 1, 2, 9)] == [1000, 900, 800, 100]
    assert scoring.rank_points(25, CFG) == 100


def test_haversine_known_distance():
    miles = scoring.haversine_miles(40.7128, -74.0060, 34.0522, -118.2437)
    assert 2440 < miles < 2460


def test_location_at_center_gets_full_rank_points():
    assert scoring.score_location((40.7128, -74.0060), False, [NYC, LA], CFG)[0] == 1000
    assert scoring.score_location((34.0522, -118.2437), False, [NYC, LA], CFG)[0] == 900


def test_location_loses_one_point_per_mile():
    newark = (40.7357, -74.1724)  # about 9 miles from the NYC center
    score, note = scoring.score_location(newark, False, [NYC, LA], CFG)
    assert 988 <= score <= 993 and "NYC" in note


def test_location_floor_zero_and_unknown():
    assert scoring.score_location((41.8781, -87.6298), False, [LA], CFG)[0] == 0  # Chicago
    assert scoring.score_location((None, None), False, [NYC], CFG)[0] == 0
    assert scoring.score_location((40.7, -74.0), False, [], CFG)[0] == 0


def test_remote_scores_as_top_area():
    score, note = scoring.score_location(None, True, [LA, NYC], CFG)
    assert score == 1000 and "remote" in note


def test_company_rank_points_and_normalization():
    targets = [{"value": "Acme Inc.", "rank": 0}, {"value": "Globex", "rank": 1}]
    assert scoring.score_company("ACME", targets, CFG)[0] == 1000
    assert scoring.score_company("Globex Corporation", targets, CFG)[0] == 900
    assert scoring.score_company("Initech", targets, CFG)[0] == 0
    assert scoring.score_company("", targets, CFG)[0] == 0


def test_title_is_best_similarity_times_rank_points():
    titles = [{"value": "Data Scientist", "rank": 0, "vec": (1.0, 0.0)},
              {"value": "Data Analyst", "rank": 1, "vec": (0.0, 1.0)}]
    assert scoring.score_title((1.0, 0.0), titles, CFG)[0] == 1000
    assert scoring.score_title((0.0, 1.0), titles, CFG)[0] == 900
    # 0.6 similar to rank 1 (600) beats 0.8 similar to rank 2 (720)? No: 720 wins.
    score, note = scoring.score_title((0.6, 0.8), titles, CFG)
    assert score == 720 and "Data Analyst" in note
    assert scoring.score_title(None, titles, CFG)[0] == 0
    assert scoring.score_title((-1.0, 0.0), titles[:1], CFG)[0] == 0


def test_phrase_overlap_is_weighted_and_whole_word():
    phrases = [{"phrase": "Python", "weight": 8}, {"phrase": "SQL", "weight": 2},
               {"phrase": "Java", "weight": 10}]
    text = "We use python, SQL and JavaScript daily."
    assert scoring.phrase_overlap(text, phrases) == pytest.approx(0.5)
    assert scoring.phrase_overlap(text, []) == 0


def test_description_embedding_only_when_no_phrases():
    cfg = {**CFG, "description": {"similarity_floor": 0.0, "similarity_ceiling": 0.8,
                                  "phrase_share": 0.5}}
    assert scoring.score_description((1.0, 0.0), [(1.0, 0.0)], "text", [], cfg)[0] == 1000
    assert scoring.score_description((0.6, 0.8), [(1.0, 0.0), (0.0, 1.0)], "text", [], cfg)[0] == 1000
    assert scoring.score_description((0.6, 0.8), [(1.0, 0.0)], "text", [], cfg)[0] == 750
    assert scoring.score_description((1.0, 0.0), [], "text", [], cfg)[0] == 0


def test_description_half_from_phrases():
    cfg = {**CFG, "description": {"similarity_floor": 0.0, "similarity_ceiling": 0.8,
                                  "phrase_share": 0.5}}
    phrases = [{"phrase": "python", "weight": 5}, {"phrase": "kafka", "weight": 5}]
    score, note = scoring.score_description((1.0, 0.0), [(1.0, 0.0)], "python role", phrases, cfg)
    assert score == 750 and "50%" in note  # 0.5 * 1000 + 0.5 * 500


def test_income_linear_between_half_and_threshold():
    s = lambda lo, hi, est=False: scoring.score_income(lo, hi, 100_000, est, CFG)
    assert s(100_000, 100_000)[0] == 1000
    assert s(150_000, None)[0] == 1000
    assert s(75_000, 75_000)[0] == 500
    assert s(50_000, 50_000)[0] == 0
    assert s(30_000, 30_000)[0] == 0
    assert s(60_000, 100_000)[0] == 600  # midpoint 80k


def test_income_missing_and_estimated_labels():
    score, note = scoring.score_income(None, None, 100_000, False, CFG)
    assert score == 500 and note == "salary not listed"
    assert "estimate" in scoring.score_income(90_000, 90_000, 100_000, True, CFG)[1]


def test_total_is_weighted_average():
    scores = {"location": 1000, "company": 0, "title": 500, "description": 500, "income": 500}
    assert scoring.total_score(scores, CFG) == 500
    cfg = {**CFG, "weights": {"location": 3, "company": 1, "title": 0, "description": 0, "income": 0}}
    assert scoring.total_score(scores, cfg) == 750


def test_score_job_returns_all_five_components():
    out = scoring.score_job(
        job_latlon=(40.7128, -74.0060), is_remote=False, company="Acme",
        title_vec=(1.0, 0.0), desc_vec=(1.0, 0.0), description="python",
        salary_min=None, salary_max=None, salary_is_estimated=False,
        areas=[NYC], companies=[{"value": "Acme", "rank": 0}],
        titles=[{"value": "Engineer", "rank": 0, "vec": (1.0, 0.0)}],
        example_vecs=[(1.0, 0.0)], phrases=[], threshold=100_000, cfg=CFG)
    assert set(out["components"]) == set(scoring.COMPONENTS)
    assert out["total"] == 900  # four 1000s and a 500 for missing salary
