"""Configurable weekday attendance reports via Google Apps Script HTTPS."""
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
DEFAULT_TIMES = ['09:00', '10:00']
EMAIL = re.compile(r'^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$')


def clean(value):
    return ' '.join(str(value).split())


def validate_settings(times, recipients):
    if not isinstance(times, list) or not 1 <= len(times) <= 12 or any(
        not isinstance(t, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t) for t in times
    ) or sorted(set(times)) != times:
        raise ValueError('確認時刻は重複のない昇順で1～12件入力してください。')
    if not isinstance(recipients, list) or not 1 <= len(recipients) <= 30 or any(
        not isinstance(addr, str) or len(addr) > 254 or not EMAIL.fullmatch(addr) for addr in recipients
    ) or len({addr.lower() for addr in recipients}) != len(recipients):
        raise ValueError('送信先メールアドレスを重複なく1～30件入力してください。')
    return times, recipients


def get_settings(conn):
    rows = dict(conn.execute("SELECT key,value FROM app_settings WHERE key IN ('report_times','report_recipients')").fetchall())
    try:
        times = json.loads(rows['report_times']) if 'report_times' in rows else DEFAULT_TIMES
        recipients = json.loads(rows['report_recipients']) if 'report_recipients' in rows else []
        if not isinstance(times, list) or not times or not isinstance(recipients, list):
            raise ValueError()
        return times, recipients
    except (ValueError, TypeError):
        return DEFAULT_TIMES, []


def save_settings(conn, times, recipients):
    validate_settings(times, recipients)
    for key, value in (('report_times', times), ('report_recipients', recipients)):
        conn.execute('''INSERT INTO app_settings(key,value,updated_at) VALUES(?,?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at''',
            (key, json.dumps(value, ensure_ascii=False), datetime.now(JST).isoformat()))


def message_parts(date, rows, when='09:00'):
    present = sum(bool(row['arrived_at']) for row in rows)
    lines = [f'【登校状況】{date} {when}時点',
             f'在籍 {len(rows)}名 ／ 登校 {present}名 ／ 未登校 {len(rows)-present}名']
    groups = {}
    for row in rows:
        groups.setdefault(row['class_name'], []).append(row)
    for name, students in groups.items():
        arrived = sum(bool(row['arrived_at']) for row in students)
        lines.extend(['', f'■ {clean(name)}：登校 {arrived}/{len(students)}名・未登校 {len(students)-arrived}名'])
        pending = [row for row in students if not row['arrived_at']]
        lines.extend(f'・{clean(row["name"])}' for row in pending)
        if not pending:
            lines.append('未登校者なし')
    return ['\n'.join(lines)]


def followup_parts(date, rows, when='10:00', first='09:00'):
    if not rows:
        return []
    arrived = sum(bool(row['arrived_at']) for row in rows)
    first_label = f'{int(first[:2])}時' if first.endswith(':00') else first
    when_label = f'{int(when[:2])}時' if when.endswith(':00') else when
    lines = [f'【登校状況】{date} {when}時点',
             f'{first_label}に未登校だった学生 {len(rows)}名 ／ 登校済み {arrived}名 ／ 未登校 {len(rows)-arrived}名']
    for row in rows:
        status = ('登校済み（' + row['arrived_at'][11:19] + '）'
                  if row['arrived_at'] else f'{when_label}時点でも未登校')
        lines.append(f'・{clean(row["class_name"])} / {clean(row["name"])}：{status}')
    return ['\n'.join(lines)]


class DeliveryError(Exception):
    def __init__(self, message, retry_after=300, permanent=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.permanent = permanent


def endpoint_url(value):
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme != 'https' or parsed.netloc != 'script.google.com'
            or not parsed.path.startswith('/macros/s/') or not parsed.path.endswith('/exec')
            or parsed.query or parsed.fragment):
        raise ValueError('Invalid Apps Script web app URL')
    return value


def send_message(config, content):
    endpoint, token, *optional_recipients = config
    report_id = hashlib.sha256(content.encode('utf-8')).hexdigest()
    payload = {'token': token, 'report_id': report_id,
               'subject': content.splitlines()[0], 'body': content}
    if optional_recipients and optional_recipients[0]:
        payload['recipients'] = optional_recipients[0]
    request = urllib.request.Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.load(response)
        if not result.get('ok'):
            raise DeliveryError('Email relay rejected request',
                                permanent=result.get('error') in ('auth', 'config', 'invalid'))
    except urllib.error.HTTPError as error:
        raise DeliveryError(f'Email relay HTTP {error.code}',
                            permanent=400 <= error.code < 500 and error.code not in (408, 429)) from None
    except (urllib.error.URLError, OSError, ValueError):
        raise DeliveryError('Email relay connection/response error') from None


@contextmanager
def db_session(connect):
    connection = connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


class Reporter:
    def __init__(self, connect, url, sender=send_message):
        self.connect, self.url, self.sender = lambda: db_session(connect), url, sender
        with self.connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS gmail_report_runs(
                report_date TEXT NOT NULL, report_time TEXT NOT NULL, state TEXT NOT NULL,
                messages TEXT NOT NULL, recipients TEXT NOT NULL DEFAULT '[]',
                lease_until REAL NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL, PRIMARY KEY(report_date,report_time))''')
            conn.execute('''CREATE TABLE IF NOT EXISTS gmail_first_snapshot(
                report_date TEXT PRIMARY KEY, report_time TEXT NOT NULL)''')
            conn.execute('''CREATE TABLE IF NOT EXISTS gmail_pending_students(
                report_date TEXT NOT NULL,student_id TEXT NOT NULL,name TEXT NOT NULL,
                class_name TEXT NOT NULL,PRIMARY KEY(report_date,student_id))''')
            # Preserve already processed 09:00/10:00 runs when upgrading an existing Volume.
            for old, when in (('gmail_daily_reports', '09:00'), ('gmail_followup_reports', '10:00')):
                exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (old,)).fetchone()
                if exists:
                    conn.execute(f'''INSERT OR IGNORE INTO gmail_report_runs
                        (report_date,report_time,state,messages,lease_until,retry_at,updated_at)
                        SELECT report_date,?,state,messages,lease_until,retry_at,updated_at FROM {old}''', (when,))
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gmail_daily_reports'").fetchone()
            if exists:
                conn.execute('''INSERT OR IGNORE INTO gmail_first_snapshot(report_date,report_time)
                    SELECT report_date,'09:00' FROM gmail_daily_reports''')

    def tick(self, now=None):
        now = (now or datetime.now(JST)).astimezone(JST)
        if now.weekday() >= 5 or (callable(self.url) and not self.url()):
            return
        with self.connect() as conn:
            times, _ = get_settings(conn)
            # Retry already frozen reports even if their scheduled time was edited.
            due = {r['report_time'] for r in conn.execute(
                "SELECT report_time FROM gmail_report_runs WHERE report_date=? AND state='pending'",
                (now.strftime('%Y-%m-%d'),))}
        for when in sorted(set(times) | due):
            if now.strftime('%H:%M') >= when:
                self._tick(now, when, when == times[0])

    def _tick(self, now, when, is_first):
        date, stamp = now.strftime('%Y-%m-%d'), now.timestamp()
        with self.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job = conn.execute('SELECT * FROM gmail_report_runs WHERE report_date=? AND report_time=?',
                               (date, when)).fetchone()
            if job is None:
                # Create snapshots only in the first ten minutes of the configured time.
                if not 0 <= stamp - datetime.strptime(date+' '+when, '%Y-%m-%d %H:%M').replace(tzinfo=JST).timestamp() < 600:
                    return
                first = conn.execute('SELECT report_time FROM gmail_first_snapshot WHERE report_date=?', (date,)).fetchone()
                cutoff = date + f' {when}:00'
                if is_first and not first:
                    rows = conn.execute('''SELECT s.student_id,s.name,s.class_name,d.arrived_at
                        FROM students s LEFT JOIN daily_attendance d
                        ON s.student_id=d.student_id AND d.attendance_date=? AND d.arrived_at<=?
                        WHERE s.active=1 ORDER BY s.class_name,s.student_id''', (date, cutoff)).fetchall()
                    conn.execute('INSERT INTO gmail_first_snapshot VALUES(?,?)', (date, when))
                    conn.executemany('INSERT OR IGNORE INTO gmail_pending_students VALUES(?,?,?,?)',
                        [(date, r['student_id'], r['name'], r['class_name']) for r in rows if not r['arrived_at']])
                    messages = message_parts(date, rows, when) if any(r['arrived_at'] for r in rows) else []
                elif first and first['report_time'] != when:
                    rows = conn.execute('''SELECT s.name,s.class_name,d.arrived_at
                        FROM gmail_pending_students s LEFT JOIN daily_attendance d
                        ON s.student_id=d.student_id AND d.attendance_date=? AND d.arrived_at<=?
                        WHERE s.report_date=? ORDER BY s.class_name,s.student_id''',
                        (date, cutoff, date)).fetchall()
                    messages = followup_parts(date, rows, when, first['report_time'])
                else:
                    return  # No first snapshot; do not invent a followup.
                _, recipients = get_settings(conn)
                conn.execute('''INSERT INTO gmail_report_runs
                    (report_date,report_time,state,messages,recipients,updated_at) VALUES(?,?,?,?,?,?)''',
                    (date, when, 'pending' if messages else 'skipped', json.dumps(messages, ensure_ascii=False),
                     json.dumps(recipients), now.isoformat()))
                job = conn.execute('SELECT * FROM gmail_report_runs WHERE report_date=? AND report_time=?',
                                   (date, when)).fetchone()
            if job['state'] != 'pending' or job['lease_until'] > stamp or job['retry_at'] > stamp:
                return
            conn.execute('UPDATE gmail_report_runs SET lease_until=? WHERE report_date=? AND report_time=?',
                         (stamp+120, date, when))
            content = json.loads(job['messages'])[0]
            recipients = json.loads(job['recipients'])
        try:
            relay=self.url() if callable(self.url) else self.url
            self.sender((*relay, recipients) if relay else (None, None, recipients), content)
        except DeliveryError as error:
            with self.connect() as conn:
                conn.execute('''UPDATE gmail_report_runs SET state=?,lease_until=0,retry_at=?,updated_at=?
                    WHERE report_date=? AND report_time=?''',
                    ('failed' if error.permanent else 'pending', stamp+error.retry_after,
                     now.isoformat(), date, when))
            print(f'[Gmail] {date} {when}: {error}', flush=True)
            return
        with self.connect() as conn:
            conn.execute('''UPDATE gmail_report_runs SET state='sent',lease_until=0,retry_at=0,updated_at=?
                WHERE report_date=? AND report_time=?''', (now.isoformat(), date, when))
        print(f'[Gmail] {date} {when}: sent', flush=True)


def start_reporter(connect, config=None, sender=send_message):
    relay = config() if callable(config) else config
    if relay is None:
        relay = (os.environ.get('GMAIL_RELAY_URL', '').strip(), os.environ.get('GMAIL_RELAY_TOKEN', '').strip())
    endpoint, token = relay or ('','')
    if (not endpoint or not token) and not callable(config):
        print('[Gmail] Disabled: set GMAIL_RELAY_URL and GMAIL_RELAY_TOKEN', flush=True)
        return
    try:
        if endpoint:endpoint_url(endpoint)
        if token and len(token) < 32:
            raise ValueError('Token too short')
    except ValueError:
        print('[Gmail] Disabled: invalid relay URL or token', flush=True)
        return
    reporter = Reporter(connect, config if callable(config) else (endpoint, token), sender=sender)

    def run():
        while True:
            try:
                reporter.tick()
            except Exception as error:
                print(f'[Gmail] Report error: {type(error).__name__}', flush=True)
            time.sleep(5)

    threading.Thread(target=run, name='gmail-daily-report', daemon=True).start()
    print('[Gmail] Weekday attendance reports enabled', flush=True)
