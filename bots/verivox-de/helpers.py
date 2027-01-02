import copy
import json
import logging
import re

import pandas as pd
import requests
from requests.adapters import HTTPAdapter, Retry


def download_data(url, headers=""):
    logging.basicConfig(level=logging.INFO)
    s = requests.Session()
    retries = Retry(total=10, backoff_factor=1,
                    status_forcelist=[502, 503, 504])
    s.mount('https://', HTTPAdapter(max_retries=retries))
    return s.get(url, headers=headers)


def update_chart(id, title="", subtitle="", notes="", data=pd.DataFrame(), options="", files=[]):  # Q helper function
    # read qConfig file
    json_file = open('./q.config.json')
    qConfig = json.load(json_file)
    # update chart properties
    for item in qConfig.get('items'):
        for environment in item.get('environments'):
            if environment.get('id') == id:
                if title != '':
                    item.get('item').update({'title': title})
                if subtitle != '':
                    item.get('item').update({'subtitle': subtitle})
                if notes != '':
                    item.get('item').update({'notes': notes})
                if data.size > 0:
                    # reset_index() and T (for transpose) are used to bring column names into the first row
                    transformed_data = data.astype(str).reset_index(
                        drop=False).T.reset_index().T.apply(list, axis=1).to_list()
                    if 'table' in item.get('item').get('data'):
                        item.get('item').get('data').update(
                            {'table': transformed_data})
                    else:
                        item.get('item').update({'data': transformed_data})
                if len(files) > 0:
                    item['item']['files'] = files
                print('Successfully updated item with id', id,
                      'on', environment.get('name'), 'environment')
                if options != '':
                    item.get('item').update({'options': options})

    # write qConfig file
    with open('./q.config.json', 'w', encoding='utf-8') as json_file:
        json.dump(qConfig, json_file, ensure_ascii=False,
                  indent=1, default=str)
    json_file.close()


def _shift_annotation_x_year(x_value, target_year: int):
    """Replace a leading 4-digit year in a Datawrapper annotation x position."""
    if not isinstance(x_value, str):
        return x_value
    match = re.match(r'^(\d{4})([/-])(\d{2})([/-])(\d{2})(.*)$', x_value)
    if not match:
        return x_value
    _, sep1, month, sep2, day, rest = match.groups()
    if month == '02' and day == '29' and not pd.Timestamp(f'{target_year}-01-01').is_leap_year:
        day = '28'
    return f'{target_year}{sep1}{month}{sep2}{day}{rest}'


def _update_year_annotation(annotation, target_year: int, reference_year: str = '2022'):
    """Shift an annotation's x-date year and update a standalone active-year label."""
    if not isinstance(annotation, dict):
        return copy.deepcopy(annotation)
    updated = copy.deepcopy(annotation)
    text = updated.get('text')
    if (
        isinstance(text, str)
        and re.fullmatch(r'20\d{2}', text.strip())
        and text.strip() != str(reference_year)
    ):
        updated['text'] = str(target_year)
    pos = updated.get('position')
    if isinstance(pos, dict) and 'x' in pos:
        pos['x'] = _shift_annotation_x_year(pos['x'], target_year)
    return updated


def build_datawrapper_year_metadata(
    chart_obj: dict | None,
    year: int | str,
    notes: str,
    series_color: str | None = None,
    reference_year: str = '2022',
) -> dict:
    """Build Datawrapper metadata patch that keeps line style, color, and annotations synced to year."""
    target_year = int(year)
    year_str = str(target_year)
    ref_str = str(reference_year)

    if not isinstance(chart_obj, dict):
        return {'annotate': {'notes': notes}}

    existing_meta = chart_obj.get('metadata', {})
    existing_vis = existing_meta.get('visualize', {}) if isinstance(existing_meta, dict) else {}

    # Preserve existing line styles and copy the active-year style onto year_str.
    existing_lines = existing_vis.get('lines') if isinstance(existing_vis.get('lines'), dict) else {}
    lines = copy.deepcopy(existing_lines)
    if isinstance(lines.get(year_str), dict):
        active_line = copy.deepcopy(lines[year_str])
    else:
        prior_year_keys = sorted(
            (k for k in lines if re.fullmatch(r'20\d{2}', str(k)) and str(k) != ref_str and isinstance(lines[k], dict)),
            key=int,
            reverse=True,
        )
        if prior_year_keys:
            active_line = copy.deepcopy(lines[prior_year_keys[0]])
        else:
            active_line = {'width': 'style1', 'directLabel': False}
    active_line.setdefault('width', 'style1')
    active_line.setdefault('directLabel', False)
    lines[year_str] = active_line

    visualize_patch: dict = {'lines': lines}

    # Ensure explicit series color for the active year while preserving existing colors.
    existing_cc = existing_vis.get('color-category') if isinstance(existing_vis.get('color-category'), dict) else {}
    existing_map = existing_cc.get('map') if isinstance(existing_cc.get('map'), dict) else {}
    color = series_color
    if not color:
        prior_color_keys = sorted(
            (k for k in existing_map if re.fullmatch(r'20\d{2}', str(k)) and str(k) != ref_str),
            key=int,
            reverse=True,
        )
        if prior_color_keys:
            color = existing_map[prior_color_keys[0]]
    if color:
        color_map = copy.deepcopy(existing_map)
        color_map[year_str] = color
        visualize_patch['color-category'] = {'map': color_map}

    # Shift all text-annotations' x-positions to target_year and update the standalone year label.
    raw_annotations = existing_vis.get('text-annotations')
    if isinstance(raw_annotations, list):
        visualize_patch['text-annotations'] = [
            _update_year_annotation(ann, target_year, reference_year=ref_str)
            for ann in raw_annotations
        ]
    elif isinstance(raw_annotations, dict):
        visualize_patch['text-annotations'] = {
            k: _update_year_annotation(v, target_year, reference_year=ref_str)
            for k, v in raw_annotations.items()
        }

    return {
        'annotate': {'notes': notes},
        'visualize': visualize_patch,
    }


def sync_datawrapper_year_chart(
    dw,
    chart_id: str,
    data: pd.DataFrame,
    title: str,
    notes: str,
    year: int | str,
    series_color: str | None = None,
) -> dict:
    """Upload data, sync year-dependent Datawrapper styling/annotations, and publish chart."""
    chart_obj = None
    try:
        chart_obj = dw.get_chart(chart_id=chart_id)
    except Exception as exc:
        logging.warning('Could not fetch existing Datawrapper metadata for %s: %s', chart_id, exc)

    metadata = build_datawrapper_year_metadata(
        chart_obj=chart_obj,
        year=year,
        notes=notes,
        series_color=series_color,
    )
    dw.add_data(chart_id=chart_id, data=data)
    dw.update_chart(chart_id=chart_id, title=title, metadata=metadata)
    dw.publish_chart(chart_id=chart_id, display=False)
    return metadata
