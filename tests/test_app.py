from fastapi.testclient import TestClient
from app import app, parse_csv, CSRF
import pytest

CSV = b'''entity_id,state,last_changed
sensor.node_a_movement_score,0.2,2026-12-23T12:00:01Z
sensor.node_b_movement_score,0.3,2026-12-23T12:00:02Z
sensor.node_c_movement_score,0.4,2026-12-23T12:00:03Z
input_select.csi_training_location,Test room,2026-12-23T12:00:00Z
input_select.csi_training_location,Not Training,2026-12-23T12:00:04Z
'''


def test_parse():
    samples, entity, labels, intervals, invalid, ignored = parse_csv(CSV)
    assert len(samples) == 3 and len(labels) == 2
    assert intervals[0][1] - intervals[0][0] == 4
    assert invalid == ignored == 0


def test_bad_csv():
    with pytest.raises(ValueError):
        parse_csv(b'wrong,column\n1,2\n')


def test_open_interval():
    assert not parse_csv(CSV.rsplit(b'input_select', 1)[0])[3]


def test_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client = TestClient(app)
    assert client.get('/health').json() == {'status':'ok'}
    data = {'name':'<script>test</script>', 'consent':'yes', 'token':CSRF}
    files = {'file':('history.csv',CSV,'text/csv')}
    response = client.post('/import',data=data,files=files,follow_redirects=False)
    assert response.status_code == 303
    url = response.headers['location']
    assert client.get(url).status_code == 200
    assert '&lt;script&gt;test&lt;/script&gt;' in client.get(url).text
    assert 'Test room' in client.get(url).text
    assert client.post('/import',data=data,files=files,follow_redirects=False).headers['location'] == url
    assert client.post(url+'/delete',data={'token':'wrong','confirm':'yes'}).status_code == 403
    assert client.post(url+'/delete',data={'token':CSRF,'confirm':'yes'},follow_redirects=False).status_code == 303
    assert client.get(url).status_code == 404


def test_consent_required(tmp_path, monkeypatch):
    monkeypatch.setenv('CSI_DB', str(tmp_path / 'lab.db'))
    client=TestClient(app)
    assert client.post('/import', data={'name':'Test','token':CSRF},files={'file':('history.csv',CSV,'text/csv')}).status_code == 400
