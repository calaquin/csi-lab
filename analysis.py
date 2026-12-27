"""Descriptive statistical analysis and diagnostics for CSI Lab experiments.

Conventions
-----------
- Percentiles: Hyndman-Fan Type 7 / NIST linear interpolation of order
  statistics (h = p * (n - 1), Q(p) = x_lo + (h - lo) * (x_hi - x_lo)).
- Standard deviation: Sample standard deviation with Bessel's correction
  (n - 1 denominator); returns None when n < 2.
- Closed label intervals: Half-open [start, end) where start <= ts < end,
  matching Home Assistant state-transition semantics and excluding trailing
  open/unfinished labels and inactive helper states.
- Correlation alignment: Non-overlapping 1-second bins (floor(ts)). Each
  sensor is represented by the arithmetic mean of actual measurements recorded
  for that sensor within the bin. Only bins containing actual measurements
  from both sensors are paired (no zero-filling, carry-forward, or
  interpolation). For location-scoped correlations, measurements are first
  sliced to each closed visit [start, end) and binned per (visit_index,
  floor(ts)) so separate visits never share a paired bin across fractional-
  second boundaries. Requires at least MIN_PAIRED_BINS = 20 paired bins
  and non-constant variance in both paired vectors.
- State-change vs. continuous-signal statistics: All descriptive statistics
  summarize recorded state-change measurements (event-weighted across stored
  records), not time-weighted integrals of a continuous signal.
"""
from bisect import bisect_left
from collections import defaultdict
import math

INACTIVE = {'not training', 'unknown', 'unavailable', ''}

# Centralized sensor-count limits
MIN_SENSORS = 1
MAX_SENSORS = 16

# Documented analysis thresholds
MIN_PAIRED_BINS = 20
EXTENDED_GAP_SECONDS = 30.0
SHORT_VISIT_SECONDS = 10.0
MIN_REPEAT_VISITS = 2
MIN_LOCATION_SAMPLES = 10
MAX_ALIAS_LENGTH = 50
MIN_COMPARE_SESSIONS = 2
MAX_COMPARE_SESSIONS = 5


def percentile_type7(sorted_vals, p):
    """Return Hyndman-Fan Type 7 percentile for a pre-sorted non-empty sequence."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return float(sorted_vals[0])
    h = p * (n - 1)
    lo = math.floor(h)
    hi = math.ceil(h)
    if lo == hi:
        return float(sorted_vals[lo])
    frac = h - lo
    return float(sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo]))


def summarize_points(points):
    """Compute descriptive statistics for a timestamp-ordered [(ts, score), ...] list.

    Missing or insufficient statistics are returned as None (never zero-filled).
    """
    n = len(points)
    if n == 0:
        return {
            'count': 0,
            'min': None,
            'max': None,
            'mean': None,
            'median': None,
            'std': None,
            'p10': None,
            'p25': None,
            'p75': None,
            'p90': None,
            'iqr': None,
            'first_ts': None,
            'last_ts': None,
        }

    scores = sorted(s for _, s in points)
    total = sum(scores)
    mean_val = total / n

    if n >= 2:
        sq_diff = sum((x - mean_val) ** 2 for x in scores)
        std_val = math.sqrt(sq_diff / (n - 1))
    else:
        std_val = None

    p10 = percentile_type7(scores, 0.10)
    p25 = percentile_type7(scores, 0.25)
    med = percentile_type7(scores, 0.50)
    p75 = percentile_type7(scores, 0.75)
    p90 = percentile_type7(scores, 0.90)

    return {
        'count': n,
        'min': float(scores[0]),
        'max': float(scores[-1]),
        'mean': float(mean_val),
        'median': med,
        'std': std_val,
        'p10': p10,
        'p25': p25,
        'p75': p75,
        'p90': p90,
        'iqr': float(p75 - p25),
        'first_ts': float(points[0][0]),
        'last_ts': float(points[-1][0]),
    }


def _slice_interval(points, timestamps, start, end):
    """Return points in half-open [start, end) using binary search."""
    lo = bisect_left(timestamps, start)
    hi = bisect_left(timestamps, end)
    return points[lo:hi]


def _bin_1s_means(points, group_id=0):
    """Aggregate actual measurements into non-overlapping (group_id, floor(ts)) 1s bins."""
    sums = defaultdict(float)
    counts = defaultdict(int)
    for ts, score in points:
        b = (group_id, math.floor(ts))
        sums[b] += score
        counts[b] += 1
    return {b: sums[b] / counts[b] for b in sums}


def pairwise_correlation(points_by_entity, entities, min_paired_bins=MIN_PAIRED_BINS, visit_slices=None):
    """Compute exploratory Pearson correlation matrix over co-occurring 1-second bins.

    When visit_slices is provided (list of per-visit {entity: [(ts, score), ...]}
    dicts), each visit is binned independently as (visit_idx, floor(ts)) so
    separate visits can never contribute measurements to the same paired bin.
    """
    n = len(entities)
    if n < 2:
        return {
            'bin_seconds': 1,
            'min_paired_bins': min_paired_bins,
            'available': False,
            'unavailable_reason': (
                'Cross-sensor correlation requires at least 2 movement-score sensors; '
                f'this recording has {n} sensor.'
            ),
            'matrix': [],
        }

    if visit_slices is not None:
        bins_map = {e: {} for e in entities}
        for v_idx, v_map in enumerate(visit_slices):
            for e in entities:
                pts = v_map.get(e)
                if pts:
                    bins_map[e].update(_bin_1s_means(pts, group_id=v_idx))
    else:
        bins_map = {e: _bin_1s_means(points_by_entity.get(e, []), group_id=0) for e in entities}

    matrix = [[None] * n for _ in range(n)]
    for i in range(n):
        bi = bins_map[entities[i]]
        for j in range(i, n):
            bj = bins_map[entities[j]]
            if i == j:
                m = len(bi)
                if m < min_paired_bins:
                    cell = {
                        'r': None,
                        'pairs': m,
                        'status': 'unavailable',
                        'reason': 'insufficient_pairs',
                    }
                else:
                    vals = list(bi.values())
                    mx = sum(vals) / m
                    sxx = sum((x - mx) ** 2 for x in vals)
                    if sxx <= 1e-12:
                        cell = {
                            'r': None,
                            'pairs': m,
                            'status': 'unavailable',
                            'reason': 'constant_values',
                        }
                    else:
                        cell = {
                            'r': 1.0,
                            'pairs': m,
                            'status': 'ok',
                            'reason': None,
                        }
                matrix[i][j] = cell
                continue

            if len(bi) <= len(bj):
                common = [b for b in bi if b in bj]
            else:
                common = [b for b in bj if b in bi]
            m = len(common)
            if m < min_paired_bins:
                cell = {
                    'r': None,
                    'pairs': m,
                    'status': 'unavailable',
                    'reason': 'insufficient_pairs',
                }
            else:
                xs = [bi[b] for b in common]
                ys = [bj[b] for b in common]
                mx = sum(xs) / m
                my = sum(ys) / m
                sxx = sum((x - mx) ** 2 for x in xs)
                syy = sum((y - my) ** 2 for y in ys)
                if sxx <= 1e-12 or syy <= 1e-12:
                    cell = {
                        'r': None,
                        'pairs': m,
                        'status': 'unavailable',
                        'reason': 'constant_values',
                    }
                else:
                    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
                    r_val = max(-1.0, min(1.0, sxy / math.sqrt(sxx * syy)))
                    cell = {
                        'r': float(r_val),
                        'pairs': m,
                        'status': 'ok',
                        'reason': None,
                    }
            matrix[i][j] = cell
            matrix[j][i] = dict(cell)

    return {
        'bin_seconds': 1,
        'min_paired_bins': min_paired_bins,
        'available': True,
        'unavailable_reason': None,
        'matrix': matrix,
    }


def _sensor_gap_and_dup_stats(points, extended_gap_s=EXTENDED_GAP_SECONDS):
    """Inspect inter-measurement deltas, extended gaps, and duplicate timestamps."""
    if not points:
        return {
            'median_delta_s': None,
            'max_delta_s': None,
            'extended_gap_count': 0,
            'extended_gaps': [],
            'duplicate_timestamps': 0,
            'conflicting_duplicates': 0,
        }

    deltas = []
    extended_gaps = []
    by_ts = defaultdict(list)
    by_ts[points[0][0]].append(points[0][1])

    for i in range(1, len(points)):
        t_prev = points[i - 1][0]
        t_curr, s_curr = points[i]
        by_ts[t_curr].append(s_curr)
        dt = t_curr - t_prev
        if dt > 0:
            deltas.append(dt)
            if dt > extended_gap_s:
                extended_gaps.append({
                    'start': float(t_prev),
                    'end': float(t_curr),
                    'duration_s': float(dt),
                })

    dup_rows = 0
    conflict_ts = 0
    for ts, vals in by_ts.items():
        if len(vals) > 1:
            dup_rows += len(vals) - 1
            if max(vals) - min(vals) > 1e-9:
                conflict_ts += 1

    deltas.sort()
    median_dt = percentile_type7(deltas, 0.50) if deltas else None
    max_dt = float(deltas[-1]) if deltas else None

    return {
        'median_delta_s': median_dt,
        'max_delta_s': max_dt,
        'extended_gap_count': len(extended_gaps),
        'extended_gaps': extended_gaps[:10],
        'duplicate_timestamps': dup_rows,
        'conflicting_duplicates': conflict_ts,
    }


def _visit_variability(visit_stats_list):
    """Compute across-visit summary statistics for repeated visits of a location."""
    means = [st['mean'] for st in visit_stats_list if st['mean'] is not None]
    medians = [st['median'] for st in visit_stats_list if st['median'] is not None]
    k = len(means)
    if k < 2:
        return {
            'contributing_visits': k,
            'mean_min': float(means[0]) if k == 1 else None,
            'mean_max': float(means[0]) if k == 1 else None,
            'mean_std': None,
            'median_min': float(medians[0]) if k == 1 else None,
            'median_max': float(medians[0]) if k == 1 else None,
        }
    avg_mean = sum(means) / k
    mean_std = math.sqrt(sum((m - avg_mean) ** 2 for m in means) / (k - 1))
    return {
        'contributing_visits': k,
        'mean_min': float(min(means)),
        'mean_max': float(max(means)),
        'mean_std': float(mean_std),
        'median_min': float(min(medians)),
        'median_max': float(max(medians)),
    }


def analyze_experiment(
    session_meta,
    entities,
    points_by_entity,
    labels,
    aliases=None,
    other_sessions=None,
):
    """Build complete Phase 0.2B descriptive statistics, correlations, and diagnostics.

    Parameters
    ----------
    session_meta : dict
        Keys: id, name, imported, label_entity, invalid, ignored.
    entities : list[str]
        Ordered canonical sensor entity IDs.
    points_by_entity : dict[str, list[tuple[float, float]]]
        Ordered (ts, score) tuples from SQLite per entity.
    labels : list[tuple[float, str]]
        Ordered (ts, room) tuples from SQLite.
    aliases : dict[str, str] | None
        Optional mapping from canonical entity_id -> user alias.
    other_sessions : list[dict] | None
        Other stored sessions with keys: id, name, entities (tuple[str]), start, end.
    """
    aliases = aliases or {}
    other_sessions = other_sessions or []

    points_by_entity = {
        e: sorted(points_by_entity.get(e, []), key=lambda p: p[0])
        for e in entities
    }
    labels = sorted(labels, key=lambda l: l[0])
    timestamps_by_entity = {
        e: [pt[0] for pt in points_by_entity[e]] for e in entities
    }

    bounds = [ts for ts, _ in labels]
    sample_bounds = []
    for e in entities:
        ts_list = timestamps_by_entity[e]
        if ts_list:
            bounds.extend((ts_list[0], ts_list[-1]))
            sample_bounds.extend((ts_list[0], ts_list[-1]))
    domain_start = min(bounds) if bounds else None
    domain_end = max(bounds) if bounds else None
    experiment_duration_s = (
        float(domain_end - domain_start)
        if domain_start is not None and domain_end is not None
        else None
    )
    min_sample_ts = min(sample_bounds) if sample_bounds else None

    # Closed active intervals [start, end)
    closed_ivs = [
        (a[0], b[0], a[1])
        for a, b in zip(labels, labels[1:])
        if a[1].casefold() not in INACTIVE and b[0] > a[0]
    ]

    sensors = []
    sensor_diag = {}
    for idx, e in enumerate(entities, 1):
        pts = points_by_entity.get(e, [])
        alias = aliases.get(e) or None
        display = alias if alias else f'Node {idx}'
        overall = summarize_points(pts)
        overall['duration_s'] = experiment_duration_s
        overall['visit_count'] = len(closed_ivs)
        overall['contributing_visits'] = sum(
            1
            for start, end, _ in closed_ivs
            if _slice_interval(pts, timestamps_by_entity[e], start, end)
        )
        sensors.append({
            'node': idx,
            'entity': e,
            'alias': alias,
            'display_name': display,
            'overall': overall,
        })
        sensor_diag[e] = _sensor_gap_and_dup_stats(pts)

    # Per-visit summaries & grouping by location
    visits = []
    loc_points = defaultdict(lambda: defaultdict(list))
    loc_visit_slices = defaultdict(list)
    loc_durations = defaultdict(float)
    loc_visit_indices = defaultdict(list)
    loc_visit_stats = defaultdict(lambda: defaultdict(list))

    for v_idx, (start, end, room) in enumerate(closed_ivs, 1):
        dur = float(end - start)
        loc_durations[room] += dur
        loc_visit_indices[room].append(v_idx)
        visit_sensors = {}
        visit_raw = {}
        missing_sensors = []
        for e in entities:
            sliced = _slice_interval(
                points_by_entity.get(e, []), timestamps_by_entity[e], start, end
            )
            visit_raw[e] = sliced
            st = summarize_points(sliced)
            st['duration_s'] = dur
            visit_sensors[e] = st
            loc_visit_stats[room][e].append(st)
            if st['count'] == 0:
                missing_sensors.append(e)
            else:
                loc_points[room][e].extend(sliced)
        loc_visit_slices[room].append(visit_raw)
        visits.append({
            'visit_index': v_idx,
            'label': room,
            'start': float(start),
            'end': float(end),
            'duration_s': dur,
            'missing_sensors': missing_sensors,
            'sensors': visit_sensors,
        })

    # Per-location profiles & across-visit variability
    locations = []
    location_correlations = {}
    for room in sorted(loc_durations):
        v_indices = loc_visit_indices[room]
        total_dur = float(loc_durations[room])
        per_sensor = {}
        per_sensor_var = {}
        for e in entities:
            pts_for_loc = sorted(loc_points[room].get(e, []), key=lambda p: p[0])
            st = summarize_points(pts_for_loc)
            st['duration_s'] = total_dur
            st['visit_count'] = len(v_indices)
            st['contributing_visits'] = sum(
                1 for vst in loc_visit_stats[room][e] if vst['count'] > 0
            )
            per_sensor[e] = st
            per_sensor_var[e] = _visit_variability(loc_visit_stats[room][e])

        locations.append({
            'label': room,
            'visit_count': len(v_indices),
            'is_single_visit': len(v_indices) < MIN_REPEAT_VISITS,
            'total_duration_s': total_dur,
            'sensors': per_sensor,
            'across_visit_variability': per_sensor_var,
        })
        location_correlations[room] = pairwise_correlation(
            {}, entities, visit_slices=loc_visit_slices[room]
        )

    # Experiment-wide correlation
    overall_correlation = pairwise_correlation(points_by_entity, entities)

    # Label diagnostics
    label_dup_ts = 0
    seen_label_ts = set()
    for ts, _ in labels:
        if ts in seen_label_ts:
            label_dup_ts += 1
        seen_label_ts.add(ts)

    carried_forward = None
    if labels and labels[0][1].casefold() not in INACTIVE:
        carried_forward = {
            'label': labels[0][1],
            'ts': float(labels[0][0]),
            'at_or_before_first_sample': (
                min_sample_ts is not None and labels[0][0] <= min_sample_ts
            ),
        }

    unfinished_trailing = None
    if labels and labels[-1][1].casefold() not in INACTIVE:
        unfinished_trailing = {
            'label': labels[-1][1],
            'ts': float(labels[-1][0]),
        }

    short_visits = [
        {
            'visit_index': v['visit_index'],
            'label': v['label'],
            'start': v['start'],
            'duration_s': v['duration_s'],
        }
        for v in visits
        if v['duration_s'] < SHORT_VISIT_SECONDS
    ]
    incomplete_visits = [
        {
            'visit_index': v['visit_index'],
            'label': v['label'],
            'start': v['start'],
            'missing_sensors': v['missing_sensors'],
        }
        for v in visits
        if v['missing_sensors']
    ]
    low_repeat_locations = []
    for loc in locations:
        low_sensors = [
            e for e in entities if loc['sensors'][e]['count'] < MIN_LOCATION_SAMPLES
        ]
        if loc['is_single_visit'] or low_sensors:
            low_repeat_locations.append({
                'label': loc['label'],
                'visit_count': loc['visit_count'],
                'is_single_visit': loc['is_single_visit'],
                'low_sample_sensors': low_sensors,
            })

    # Overlapping sessions check (matching sorted sensor configuration)
    canonical_tuple = tuple(sorted(entities))
    overlapping_sessions = []
    if domain_start is not None and domain_end is not None:
        for other in other_sessions:
            if other['id'] == session_meta['id']:
                continue
            if tuple(sorted(other['entities'])) != canonical_tuple:
                continue
            o_start, o_end = other['start'], other['end']
            if o_start is None or o_end is None:
                continue
            if o_end >= domain_start and domain_end >= o_start:
                overlap_s = max(0.0, min(domain_end, o_end) - max(domain_start, o_start))
                overlapping_sessions.append({
                    'id': other['id'],
                    'name': other['name'],
                    'start': float(o_start),
                    'end': float(o_end),
                    'overlap_seconds': float(overlap_s),
                })

    diagnostics = {
        'invalid_records': session_meta['invalid'],
        'ignored_records': session_meta['ignored'],
        'domain_start': domain_start,
        'domain_end': domain_end,
        'duration_s': experiment_duration_s,
        'per_sensor': sensor_diag,
        'label_duplicate_timestamps': label_dup_ts,
        'carried_forward_initial_label': carried_forward,
        'unfinished_trailing_label': unfinished_trailing,
        'short_visits': short_visits,
        'incomplete_visits': incomplete_visits,
        'low_repeat_locations': low_repeat_locations,
        'overlapping_sessions': overlapping_sessions,
    }

    return {
        'session_id': session_meta['id'],
        'name': session_meta['name'],
        'label_entity': session_meta['label_entity'],
        'sensor_count': len(sensors),
        'sensors': sensors,
        'locations': locations,
        'visits': visits,
        'correlations': {
            'overall': overall_correlation,
            'by_location': location_correlations,
        },
        'diagnostics': diagnostics,
        'conventions': {
            'percentile': 'Hyndman-Fan Type 7 (linear interpolation of order statistics)',
            'std': 'Sample standard deviation (n - 1 denominator; None when n < 2)',
            'whiskers': 'Observed minimum and maximum (no outlier clipping)',
            'interval_bounds': 'Half-open [start, end) closed manual label intervals',
            'correlation_alignment': 'Non-overlapping 1-second bins (floor(ts)); bin arithmetic mean; paired actual measurements only; per-visit binning for location scopes',
            'state_change_semantics': 'Event-weighted descriptive statistics of recorded state changes (not time-weighted statistics of a continuous signal)',
            'thresholds': {
                'min_paired_bins': MIN_PAIRED_BINS,
                'extended_gap_seconds': EXTENDED_GAP_SECONDS,
                'short_visit_seconds': SHORT_VISIT_SECONDS,
                'min_repeat_visits': MIN_REPEAT_VISITS,
                'min_location_samples': MIN_LOCATION_SAMPLES,
            },
        },
    }


def _recording_level_variability(stats_list):
    """Compute unweighted descriptive spread across per-recording summaries.

    Never pools raw measurement events across recordings so exports with more
    state-change rows do not receive disproportionate weight.
    """
    means = [st['mean'] for st in stats_list if st is not None and st['mean'] is not None]
    medians = [st['median'] for st in stats_list if st is not None and st['median'] is not None]
    k = len(means)
    if k == 0:
        return {
            'contributing_recordings': 0,
            'mean_min': None,
            'mean_max': None,
            'mean_of_means': None,
            'mean_sd': None,
            'median_min': None,
            'median_max': None,
            'median_of_medians': None,
        }
    if k == 1:
        return {
            'contributing_recordings': 1,
            'mean_min': float(means[0]),
            'mean_max': float(means[0]),
            'mean_of_means': float(means[0]),
            'mean_sd': None,
            'median_min': float(medians[0]),
            'median_max': float(medians[0]),
            'median_of_medians': float(medians[0]),
        }
    avg_mean = sum(means) / k
    mean_sd = math.sqrt(sum((m - avg_mean) ** 2 for m in means) / (k - 1))
    sorted_meds = sorted(medians)
    return {
        'contributing_recordings': k,
        'mean_min': float(min(means)),
        'mean_max': float(max(means)),
        'mean_of_means': float(avg_mean),
        'mean_sd': float(mean_sd),
        'median_min': float(sorted_meds[0]),
        'median_max': float(sorted_meds[-1]),
        'median_of_medians': percentile_type7(sorted_meds, 0.50),
    }


def compare_experiments(analyses):
    """Build cross-experiment comparison and repeatability diagnostics.

    Reuses Phase 0.2B per-session ``analyze_experiment`` outputs. Matches
    sensors strictly by canonical ``entity_id`` (never by alias or positional
    node index) and never pools raw measurement events across recordings.
    """
    if not (MIN_COMPARE_SESSIONS <= len(analyses) <= MAX_COMPARE_SESSIONS):
        raise ValueError(
            f'Select between {MIN_COMPARE_SESSIONS} and {MAX_COMPARE_SESSIONS} experiments to compare.'
        )

    summaries = []
    config_groups = defaultdict(list)
    for a in analyses:
        diag = a['diagnostics']
        sensors = a['sensors']
        canonical_entities = sorted(s['entity'] for s in sensors)
        config_key = tuple(canonical_entities)
        config_groups[config_key].append({'id': a['session_id'], 'name': a['name']})
        summaries.append({
            'session_id': a['session_id'],
            'name': a['name'],
            'label_entity': a['label_entity'],
            'domain_start': diag['domain_start'],
            'domain_end': diag['domain_end'],
            'duration_s': diag['duration_s'],
            'total_samples': sum(s['overall']['count'] for s in sensors),
            'location_count': len(a['locations']),
            'locations': [loc['label'] for loc in a['locations']],
            'closed_visit_count': len(a['visits']),
            'total_labeled_duration_s': sum(loc['total_duration_s'] for loc in a['locations']),
            'canonical_entities': canonical_entities,
            'sensor_count': len(sensors),
            'sensors': [
                {
                    'entity': s['entity'],
                    'node': s['node'],
                    'alias': s['alias'],
                    'display_name': s['display_name'],
                    'count': s['overall']['count'],
                }
                for s in sorted(sensors, key=lambda item: item['entity'])
            ],
            'invalid_records': diag['invalid_records'],
            'ignored_records': diag['ignored_records'],
            'carried_forward_initial_label': diag['carried_forward_initial_label'],
            'unfinished_trailing_label': diag['unfinished_trailing_label'],
            'short_visit_count': len(diag['short_visits']),
            'incomplete_visit_count': len(diag['incomplete_visits']),
        })

    # Detect pairwise time-range overlaps among the selected experiments
    overlapping_pairs = []
    overlap_ids_by_session = defaultdict(list)
    for i in range(len(summaries)):
        si = summaries[i]
        if si['domain_start'] is None or si['domain_end'] is None:
            continue
        for j in range(i + 1, len(summaries)):
            sj = summaries[j]
            if sj['domain_start'] is None or sj['domain_end'] is None:
                continue
            if sj['domain_end'] >= si['domain_start'] and si['domain_end'] >= sj['domain_start']:
                overlap_s = max(
                    0.0,
                    min(si['domain_end'], sj['domain_end']) - max(si['domain_start'], sj['domain_start']),
                )
                same_cfg = tuple(si['canonical_entities']) == tuple(sj['canonical_entities'])
                overlapping_pairs.append({
                    'session_a': {'id': si['session_id'], 'name': si['name']},
                    'session_b': {'id': sj['session_id'], 'name': sj['name']},
                    'overlap_seconds': float(overlap_s),
                    'matching_sensors': same_cfg,
                })
                overlap_ids_by_session[si['session_id']].append(sj['name'])
                overlap_ids_by_session[sj['session_id']].append(si['name'])

    for s in summaries:
        s['overlapping_names'] = overlap_ids_by_session.get(s['session_id'], [])

    matching_sensors = len(config_groups) == 1
    canonical_sensors = []
    if matching_sensors:
        # Use canonical sorted entity order; show all aliases observed per entity across selected recordings
        ref_entities = next(iter(config_groups))
        for e in ref_entities:
            aliases_seen = []
            for a in analyses:
                match = next((s for s in a['sensors'] if s['entity'] == e), None)
                if match and match['alias'] and match['alias'] not in aliases_seen:
                    aliases_seen.append(match['alias'])
            canonical_sensors.append({
                'entity': e,
                'display_name': aliases_seen[0] if len(aliases_seen) == 1 else (', '.join(aliases_seen) if aliases_seen else e),
                'aliases': aliases_seen,
            })

    # Location coverage & repeatability across all selected recordings
    loc_map_by_session = {
        a['session_id']: {loc['label']: loc for loc in a['locations']}
        for a in analyses
    }
    all_location_names = sorted({
        loc['label'] for a in analyses for loc in a['locations']
    })

    location_comparisons = []
    single_recording_locations = []
    multi_recording_locations = []
    duration_coverage_notes = []
    missing_sensor_observations = []

    for loc_name in all_location_names:
        present_sessions = []
        per_recording = []
        for a in analyses:
            loc = loc_map_by_session[a['session_id']].get(loc_name)
            if loc is None:
                per_recording.append({
                    'session_id': a['session_id'],
                    'session_name': a['name'],
                    'present': False,
                    'visit_count': 0,
                    'duration_s': 0.0,
                    'sensors': {},
                })
            else:
                present_sessions.append({'id': a['session_id'], 'name': a['name']})
                sensor_dict = {}
                for e in (s['entity'] for s in canonical_sensors) if matching_sensors else sorted(loc['sensors']):
                    st = loc['sensors'].get(e)
                    if st is not None:
                        sensor_dict[e] = st
                        if st['count'] == 0:
                            missing_sensor_observations.append({
                                'session_id': a['session_id'],
                                'session_name': a['name'],
                                'location': loc_name,
                                'entity': e,
                            })
                per_recording.append({
                    'session_id': a['session_id'],
                    'session_name': a['name'],
                    'present': True,
                    'visit_count': loc['visit_count'],
                    'duration_s': loc['total_duration_s'],
                    'sensors': sensor_dict,
                })

        rec_count = len(present_sessions)
        is_single = rec_count < 2
        if is_single:
            single_recording_locations.append({
                'label': loc_name,
                'recording': present_sessions[0],
            })
        else:
            multi_recording_locations.append({
                'label': loc_name,
                'recording_count': rec_count,
                'recordings': present_sessions,
            })
            durs = [r['duration_s'] for r in per_recording if r['present']]
            vcounts = [r['visit_count'] for r in per_recording if r['present']]
            duration_coverage_notes.append({
                'label': loc_name,
                'recording_count': rec_count,
                'min_duration_s': float(min(durs)),
                'max_duration_s': float(max(durs)),
                'min_visits': min(vcounts),
                'max_visits': max(vcounts),
            })

        across_recording = {}
        if matching_sensors:
            for cs in canonical_sensors:
                e = cs['entity']
                rec_stats = [
                    r['sensors'].get(e) for r in per_recording if r['present']
                ]
                across_recording[e] = _recording_level_variability(rec_stats)

        location_comparisons.append({
            'label': loc_name,
            'recordings_present': rec_count,
            'total_recordings': len(analyses),
            'is_single_recording': is_single,
            'per_recording': per_recording,
            'across_recording': across_recording,
        })

    short_and_unfinished_issues = [
        {
            'session_id': s['session_id'],
            'session_name': s['name'],
            'short_visit_count': s['short_visit_count'],
            'incomplete_visit_count': s['incomplete_visit_count'],
            'has_carried_forward_initial': s['carried_forward_initial_label'] is not None,
            'has_unfinished_trailing': s['unfinished_trailing_label'] is not None,
        }
        for s in summaries
        if (
            s['short_visit_count'] > 0
            or s['incomplete_visit_count'] > 0
            or s['carried_forward_initial_label'] is not None
            or s['unfinished_trailing_label'] is not None
        )
    ]

    repeatability_diagnostics = {
        'matching_sensors': matching_sensors,
        'distinct_configurations': [
            {'entities': list(cfg), 'sessions': sess_list}
            for cfg, sess_list in config_groups.items()
        ],
        'single_recording_locations': single_recording_locations,
        'multi_recording_locations': multi_recording_locations,
        'overlapping_pairs': overlapping_pairs,
        'duration_and_coverage': duration_coverage_notes,
        'missing_sensor_observations': missing_sensor_observations,
        'short_and_unfinished_issues': short_and_unfinished_issues,
    }

    return {
        'session_ids': [s['session_id'] for s in summaries],
        'matching_sensors': matching_sensors,
        'unavailable_reason': (
            None
            if matching_sensors
            else 'Selected experiments use different canonical sensor entity configurations. Per-sensor cross-experiment comparisons are disabled rather than equating different sensors.'
        ),
        'canonical_sensors': canonical_sensors,
        'summaries': summaries,
        'locations': location_comparisons,
        'repeatability_diagnostics': repeatability_diagnostics,
        'conventions': {
            'recording_weighting': 'Equal weight per recording summary (raw measurement events are never pooled across recordings)',
            'sensor_matching': 'Canonical sensor entity_id only (aliases and positional node indices are not used to match sensors across recordings)',
            'state_change_semantics': 'Event-weighted descriptive statistics of recorded state changes (not time-weighted statistics of a continuous signal)',
        },
    }
