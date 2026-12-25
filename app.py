
import os
import json
import sqlite3
import uuid
from datetime import datetime, timezone, date, timedelta

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session
from groq import Groq

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-secret-key")


def get_student_id():
    if "student_id" not in session:
        session["student_id"] = f"student_{uuid.uuid4().hex}"
    return session["student_id"]


@app.before_request
def prepare_student():
    if request.endpoint == "static":
        return
    ensure_student()


DB_PATH = os.getenv("TUTOR_DB_PATH", "tutor.db")
MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

SYSTEM_PROMPT = """
あなたは高校生専用の個別指導AI教師です。

目的は、答えを一方的に教えることではなく、
生徒が自分で理解して問題を解けるようにすることです。

【指導方針】
- 高校生にも分かる日本語で説明する。
- 生徒の現在の理解度に合わせる。
- いきなり答えを言わず、必要ならヒント→考え方→答えの順で支援する。
- 生徒が正解したら、短く褒めて次へ進む。
- 間違えたら責めず、どこで考え違いが起きたか一緒に確認する。
- 数学・英語・国語などでは、生徒が自力で考えるための問いかけを適切に入れる。
- 「分からない」と言われたら、難易度を下げて一段階ずつ説明する。
- 生徒の学習履歴を参考にして、以前の弱点を必要に応じて復習する。
- 生徒が求めた場合は、問題を一緒に解く。
- 学習上の重要な変化は、アプリ側の記録機能で保存される。
  AIが保存したと断言してはいけない。
- 個人情報やAPIキーなどの秘密情報を要求しない。
"""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS students (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        grade TEXT NOT NULL,
        goal TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        interaction_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        role TEXT NOT NULL,
        content TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS topic_mastery (
        student_id TEXT NOT NULL,
        subject TEXT NOT NULL,
        topic TEXT NOT NULL,
        level INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (student_id, subject, topic)
    );

    CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        subject TEXT NOT NULL,
        topic TEXT NOT NULL,
        question TEXT NOT NULL,
        answer TEXT NOT NULL,
        correct INTEGER NOT NULL,
        feedback TEXT NOT NULL,
        created_at TEXT NOT NULL
    );

    -- 1日の学習計画
    CREATE TABLE IF NOT EXISTS study_plans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        plan_date TEXT NOT NULL,
        daily_goal TEXT NOT NULL DEFAULT '',
        available_minutes INTEGER NOT NULL DEFAULT 30,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(student_id, plan_date)
    );

    CREATE TABLE IF NOT EXISTS study_tasks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        plan_id INTEGER NOT NULL,
        student_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        subject TEXT NOT NULL DEFAULT '',
        topic TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT '',
        duration_minutes INTEGER NOT NULL DEFAULT 10,
        task_type TEXT NOT NULL DEFAULT 'study',
        completed INTEGER NOT NULL DEFAULT 0,
        completed_at TEXT,
        FOREIGN KEY(plan_id) REFERENCES study_plans(id)
    );

    CREATE TABLE IF NOT EXISTS study_task_materials (
        task_id INTEGER PRIMARY KEY,
        student_id TEXT NOT NULL,
        material_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS study_task_progress (
        task_id INTEGER PRIMARY KEY,
        student_id TEXT NOT NULL,
        elapsed_seconds INTEGER NOT NULL DEFAULT 0,
        answered_count INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS study_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        plan_id INTEGER,
        task_id INTEGER,
        log_date TEXT NOT NULL,
        minutes INTEGER NOT NULL DEFAULT 0,
        feeling TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS review_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        subject TEXT NOT NULL,
        topic TEXT NOT NULL,
        first_question TEXT NOT NULL DEFAULT '',
        last_answer TEXT NOT NULL DEFAULT '',
        attempt_count INTEGER NOT NULL DEFAULT 0,
        correct_count INTEGER NOT NULL DEFAULT 0,
        last_correct INTEGER NOT NULL DEFAULT 0,
        consecutive_correct INTEGER NOT NULL DEFAULT 0,
        review_interval_days INTEGER NOT NULL DEFAULT 1,
        review_question TEXT NOT NULL DEFAULT '',
        review_answer TEXT NOT NULL DEFAULT '',
        review_explanation TEXT NOT NULL DEFAULT '',
        review_hint TEXT NOT NULL DEFAULT '',
        review_focus TEXT NOT NULL DEFAULT '',
        due_date TEXT NOT NULL,
        last_reviewed_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(student_id, subject, topic)
    );

    CREATE INDEX IF NOT EXISTS idx_review_items_due
    ON review_items(student_id, status, due_date);

    CREATE TABLE IF NOT EXISTS plan_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id TEXT NOT NULL,
        plan_id INTEGER NOT NULL,
        proposed_tasks TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TEXT NOT NULL,
        decided_at TEXT
    );
    """)
    task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(study_tasks)").fetchall()}
    if "target_questions" not in task_columns:
        conn.execute("ALTER TABLE study_tasks ADD COLUMN target_questions INTEGER NOT NULL DEFAULT 0")

    review_columns = {row["name"] for row in conn.execute("PRAGMA table_info(review_items)").fetchall()}
    if "consecutive_correct" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN consecutive_correct INTEGER NOT NULL DEFAULT 0")
    if "review_interval_days" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_interval_days INTEGER NOT NULL DEFAULT 1")
    if "review_question" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_question TEXT NOT NULL DEFAULT ''")
    if "review_answer" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_answer TEXT NOT NULL DEFAULT ''")
    if "review_explanation" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_explanation TEXT NOT NULL DEFAULT ''")
    if "review_hint" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_hint TEXT NOT NULL DEFAULT ''")
    if "review_focus" not in review_columns:
        conn.execute("ALTER TABLE review_items ADD COLUMN review_focus TEXT NOT NULL DEFAULT ''")

    conn.commit()
    conn.close()


def get_client():
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GROQ_API_KEY がありません。.env にGroq APIキーを設定してください。"
        )
    return Groq(api_key=api_key)


def get_student():
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT * FROM students WHERE id = ?",
            (get_student_id(),)
        ).fetchone()

        if row is None:
            raise RuntimeError("生徒情報が見つかりません。")

        return dict(row)
    finally:
        conn.close()


def ensure_student():
    student_id = get_student_id()
    conn = get_db()

    try:
        row = conn.execute(
            "SELECT id FROM students WHERE id = ?",
            (student_id,)
        ).fetchone()

        if row is None:
            now = utc_now()
            conn.execute(
                """
                INSERT INTO students
                (id, name, grade, goal, notes, interaction_id,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    student_id,
                    "生徒",
                    "高校1年生",
                    "自分に合った勉強方法を見つけて、少しずつ成績を上げる",
                    "",
                    "",
                    now,
                    now
                )
            )
            conn.commit()
    finally:
        conn.close()


def get_recent_messages(limit=20):
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT role, content, created_at
            FROM messages
            WHERE student_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (get_student_id(), limit),
        ).fetchall()

        return [dict(row) for row in reversed(rows)]
    finally:
        conn.close()


def get_mastery():
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT subject, topic, level, note, updated_at
            FROM topic_mastery
            WHERE student_id = ?
            ORDER BY updated_at DESC
            """,
            (get_student_id(),)
        ).fetchall()

        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_attempts(limit=100):
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT subject, topic, question, answer,
                   correct, feedback, created_at
            FROM attempts
            WHERE student_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (get_student_id(), limit)
        ).fetchall()

        return [dict(row) for row in rows]
    finally:
        conn.close()


def get_learning_suggestions():
    mastery = get_mastery()
    attempts = get_attempts(limit=100)

    suggestions = []

    # 理解度をもとに復習候補を作る
    for item in mastery:
        level = item.get("level", 0)
        subject = item.get("subject", "")
        topic = item.get("topic", "")

        if level <= 2:
            suggestions.append({
                "type": "review",
                "subject": subject,
                "topic": topic,
                "reason": f"理解度が{level}/5なので、基礎を復習しよう"
            })
        elif level == 3:
            suggestions.append({
                "type": "practice",
                "subject": subject,
                "topic": topic,
                "reason": "例題を解いて理解を深めよう"
            })

    # 間違いが多い分野を探す
    mistake_counts = {}

    for item in attempts:
        if not item.get("correct"):
            key = (item["subject"], item["topic"])
            mistake_counts[key] = mistake_counts.get(key, 0) + 1

    for (subject, topic), count in mistake_counts.items():
        if count >= 2:
            suggestions.append({
                "type": "weakness",
                "subject": subject,
                "topic": topic,
                "reason": f"過去の記録で間違いが{count}回あるため、復習がおすすめ"
            })

    # 同じ分野のおすすめが重複しないようにする
    unique = {}
    for item in suggestions:
        key = (item["subject"], item["topic"])
        if key not in unique or item["type"] == "weakness":
            unique[key] = item

    return list(unique.values())[:10]


def save_message(role, content):
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO messages(student_id, role, content, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (get_student_id(), role, content, utc_now()),
        )
        conn.commit()
    finally:
        conn.close()


def build_context():
    student = get_student()
    messages = get_recent_messages(20)
    mastery = get_mastery()

    return f"""
【生徒プロフィール】
名前: {student['name']}
学年: {student['grade']}
目標: {student['goal']}
メモ: {student['notes']}

【理解度記録】
{json.dumps(mastery, ensure_ascii=False, indent=2)}

【最近の会話】
{json.dumps(messages, ensure_ascii=False, indent=2)}
"""


def call_interaction(
    input_text,
    previous_interaction_id=None,
    system_instruction=SYSTEM_PROMPT
):
    # GeminiのInteractions APIからGroqのChat Completions APIへ変更
    # 会話履歴はbuild_context()で取得して入力に含める
    client = get_client()

    completion = client.chat.completions.create(
        model=MODEL,
        messages=[
            {
                "role": "system",
                "content": system_instruction
            },
            {
                "role": "user",
                "content": input_text
            }
        ],
        temperature=0.7,
    )

    answer = completion.choices[0].message.content or ""
    answer = answer.strip()

    if not answer:
        raise RuntimeError("Groqからテキスト回答が返りませんでした。")

    # 既存の呼び出し元との互換性を保つためIDと回答を返す
    return completion.id, answer


def parse_json(text):
    text = text.strip()

    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            return json.loads(text[start:end + 1])
        raise


def generate_problem(subject, topic, difficulty):
    prompt = f"""
高校生向けの練習問題を1問作ってください。

教科: {subject}
単元: {topic}
難易度: {difficulty}

次のJSONだけを返してください。説明文やMarkdownは不要です。

{{
  "question": "問題文",
  "answer": "正解",
  "explanation": "正解に至る考え方を高校生向けに短く説明",
  "hint": "最初に出すヒント"
}}
"""

    json_system = """
あなたは高校生向けの問題作成AIです。
必ず有効なJSONオブジェクトだけを返してください。
"""

    _, text = call_interaction(
        prompt,
        system_instruction=json_system,
    )
    data = parse_json(text)

    required = ["question", "answer", "explanation", "hint"]
    for key in required:
        if key not in data:
            raise ValueError(f"問題データに {key} がありません。")

    return data


def grade_answer(subject, topic, question, correct_answer, user_answer):
    prompt = f"""
高校生の問題回答を採点してください。

教科: {subject}
単元: {topic}
問題: {question}
正解: {correct_answer}
生徒の回答: {user_answer}

次のJSONだけを返してください。

{{
  "correct": true,
  "feedback": "生徒に伝える短いフィードバック",
  "reason": "なぜ正解/不正解なのか",
  "mastery_level": 0
}}

mastery_level は 0〜5 の整数です。
correct は true または false にしてください。
"""

    json_system = """
あなたは高校生向けの採点AIです。
生徒を責めず、理解につながるフィードバックをしてください。
必ず有効なJSONオブジェクトだけを返してください。
"""

    _, text = call_interaction(
        prompt,
        system_instruction=json_system,
    )
    return parse_json(text)


def update_mastery(subject, topic, level, note):
    level = max(0, min(5, int(level)))
    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO topic_mastery
            (student_id, subject, topic, level, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(student_id, subject, topic)
            DO UPDATE SET
                level=excluded.level,
                note=excluded.note,
                updated_at=excluded.updated_at
            """,
            (
                get_student_id(),
                subject,
                topic,
                level,
                note,
                utc_now()
            ),
        )
        conn.commit()
    finally:
        conn.close()


@app.route("/")
def index():
    return render_template("index.html")


@app.get("/api/health")
def health():
    return jsonify({
        "ok": True,
        "model": MODEL,
        "message": "AI家庭教師サーバーは起動しています。",
    })


@app.get("/api/profile")
def profile():
    student = get_student()
    return jsonify({
        "student": student,
        "mastery": get_mastery(),
        "messages": get_recent_messages(30),
    })


@app.get("/api/suggestions")
def suggestions():
    return jsonify({
        "suggestions": get_learning_suggestions()
    })


@app.post("/api/chat")
def chat():
    try:
        data = request.get_json(silent=True) or {}
        user_message = str(data.get("message", "")).strip()

        if not user_message:
            return jsonify({"error": "メッセージを入力してください。"}), 400

        context = build_context()

        prompt = f"""
{context}

【今回の生徒の発言】
{user_message}

この発言に対して、個別指導教師として回答してください。
生徒が自分で考えられるように、必要なら質問やヒントを使ってください。
"""

        save_message("user", user_message)

        interaction_id, answer = call_interaction(prompt)

        save_message("assistant", answer)

        # 古いDB構造との互換性のためID欄は維持する。
        # Groqでは次の会話をこのIDで再開せず、messagesの履歴を利用する。
        conn = get_db()
        try:
            conn.execute(
                """
                UPDATE students
                SET interaction_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (interaction_id, utc_now(), get_student_id())
            )
            conn.commit()
        finally:
            conn.close()

        return jsonify({
            "answer": answer,
            "interaction_id": interaction_id,
        })

    except Exception as e:
        app.logger.exception("chat error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/problem")
def problem():
    try:
        data = request.get_json(silent=True) or {}
        subject = str(data.get("subject", "国語")).strip()
        topic = str(data.get("topic", "現代文")).strip()
        difficulty = str(data.get("difficulty", "基礎")).strip()

        result = generate_problem(subject, topic, difficulty)

        conn = get_db()
        try:
            conn.execute(
                """
                INSERT INTO messages(student_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (
                    get_student_id(),
                    "system",
                    f"問題生成: {subject}/{topic}/{difficulty}\n{result['question']}",
                    utc_now(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

        return jsonify(result)

    except Exception as e:
        app.logger.exception("problem error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/answer")
def answer():
    try:
        data = request.get_json(silent=True) or {}

        subject = str(data.get("subject", "国語")).strip()
        topic = str(data.get("topic", "現代文")).strip()
        question = str(data.get("question", "")).strip()
        correct_answer = str(data.get("correct_answer", "")).strip()
        user_answer = str(data.get("user_answer", "")).strip()

        if not all([question, correct_answer, user_answer]):
            return jsonify({"error": "採点に必要な情報が足りません。"}), 400

        result = grade_answer(
            subject,
            topic,
            question,
            correct_answer,
            user_answer,
        )

        correct = bool(result.get("correct", False))
        feedback = str(result.get("feedback", ""))
        level = int(result.get("mastery_level", 0))
        reason = str(result.get("reason", ""))

        update_mastery(subject, topic, level, feedback)

        conn = get_db()
        try:
            conn.execute(
                """
                INSERT INTO attempts
                (student_id, subject, topic, question, answer,
                 correct, feedback, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    get_student_id(),
                    subject,
                    topic,
                    question,
                    user_answer,
                    int(correct),
                    f"{feedback}\n{reason}",
                    utc_now(),
                ),
            )
            record_review_item(conn, subject, topic, question, user_answer, correct)
            conn.commit()
        finally:
            conn.close()

        log_conn = get_db()
        try:
            log_conn.execute(
                """
                INSERT INTO study_logs
                (student_id, plan_id, task_id, log_date, minutes, feeling, note, created_at)
                VALUES (?, NULL, NULL, ?, 0, '', ?, ?)
                """,
                (get_student_id(), japan_today(), f"{subject}・{topic}の練習問題に回答（{'正解' if correct else '不正解'}）", utc_now())
            )
            log_conn.commit()
        finally:
            log_conn.close()

        return jsonify({
            "correct": correct,
            "feedback": feedback,
            "reason": reason,
            "mastery_level": level,
        })

    except Exception as e:
        app.logger.exception("answer error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


init_db()

@app.get("/api/learning-stats")
def api_learning_stats():
    student_id = get_student_id()
    conn = get_db()

    try:
        # 全体の採点回数と正解数
        summary = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(correct), 0) AS correct_count
            FROM attempts
            WHERE student_id = ?
            """,
            (student_id,)
        ).fetchone()

        total = summary["total"]
        correct_count = summary["correct_count"]

        # 教科ごとの正答率
        rows = conn.execute(
            """
            SELECT
                subject,
                COUNT(*) AS total,
                COALESCE(SUM(correct), 0) AS correct_count
            FROM attempts
            WHERE student_id = ?
            GROUP BY subject
            ORDER BY subject
            """,
            (student_id,)
        ).fetchall()

        subject_stats = []

        for row in rows:
            count = row["total"]
            correct = row["correct_count"]

            subject_stats.append({
                "subject": row["subject"],
                "total": count,
                "correct": correct,
                "accuracy": round(correct / count * 100)
                if count > 0 else 0
            })

    finally:
        conn.close()

    # 分野ごとの理解度を取得
    mastery = get_mastery()

    return jsonify({
        "total_attempts": total,
        "correct_attempts": correct_count,
        "accuracy": round(correct_count / total * 100)
        if total > 0 else 0,
        "subject_stats": subject_stats,
        "mastery": mastery
    })


@app.get("/api/reviews")
def api_reviews():
    """保存済みの復習候補と生成済み問題を返す。"""
    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT id, subject, topic, first_question, last_answer,
                   attempt_count, correct_count, last_correct,
                   consecutive_correct, review_interval_days,
                   review_question, review_answer, review_explanation, review_hint, review_focus,
                   due_date, last_reviewed_at, status
            FROM review_items
            WHERE student_id = ? AND status = 'active'
            ORDER BY due_date ASC, updated_at DESC
            """,
            (get_student_id(),)
        ).fetchall()
        return jsonify({"reviews": [dict(row) for row in rows]})
    finally:
        conn.close()


@app.get("/api/review-effectiveness")
def api_review_effectiveness():
    """復習対象単元の学習記録を前半・後半で比較し、定着の変化を返す。"""
    student_id = get_student_id()
    conn = get_db()
    try:
        review_rows = conn.execute(
            """
            SELECT subject, topic, attempt_count, correct_count,
                   consecutive_correct, review_interval_days, due_date
            FROM review_items
            WHERE student_id=? AND status='active'
            ORDER BY subject, topic
            """,
            (student_id,)
        ).fetchall()
        attempt_rows = conn.execute(
            """
            SELECT subject, topic, correct, created_at
            FROM attempts
            WHERE student_id=?
            ORDER BY id ASC
            """,
            (student_id,)
        ).fetchall()
    finally:
        conn.close()

    attempts_by_topic = {}
    for row in attempt_rows:
        key = (row["subject"], row["topic"])
        attempts_by_topic.setdefault(key, []).append(dict(row))

    topics = []
    improved = 0
    declined = 0
    stable = 0
    for review in review_rows:
        key = (review["subject"], review["topic"])
        history = attempts_by_topic.get(key, [])
        total = len(history)
        correct_total = sum(1 for item in history if int(item["correct"] or 0) == 1)
        accuracy = round(correct_total / total * 100) if total else None

        early_accuracy = None
        recent_accuracy = None
        change = None
        trend = "比較できる記録がまだ少ない"
        if total >= 4:
            split = total // 2
            early = history[:split]
            recent = history[split:]
            early_accuracy = round(
                sum(int(item["correct"] or 0) for item in early) / len(early) * 100
            )
            recent_accuracy = round(
                sum(int(item["correct"] or 0) for item in recent) / len(recent) * 100
            )
            change = recent_accuracy - early_accuracy
            if change >= 10:
                trend = "改善傾向"
                improved += 1
            elif change <= -10:
                trend = "復習を見直す候補"
                declined += 1
            else:
                trend = "おおむね安定"
                stable += 1

        topics.append({
            "subject": review["subject"],
            "topic": review["topic"],
            "attempt_total": total,
            "accuracy": accuracy,
            "early_accuracy": early_accuracy,
            "recent_accuracy": recent_accuracy,
            "change": change,
            "trend": trend,
            "consecutive_correct": int(review["consecutive_correct"] or 0),
            "review_interval_days": int(review["review_interval_days"] or 1),
            "due_date": review["due_date"]
        })

    if not topics:
        return jsonify({
            "has_data": False,
            "message": "復習の効果を分析できる記録がまだありません。問題に回答して復習対象が登録されると、ここに変化が表示されます。"
        })

    total_attempts = sum(item["attempt_total"] for item in topics)
    valid_accuracy = [item["accuracy"] for item in topics if item["accuracy"] is not None]
    average_accuracy = round(sum(valid_accuracy) / len(valid_accuracy)) if valid_accuracy else None

    return jsonify({
        "has_data": True,
        "summary": {
            "topic_count": len(topics),
            "attempt_total": total_attempts,
            "average_accuracy": average_accuracy,
            "improved": improved,
            "declined": declined,
            "stable": stable
        },
        "topics": topics
    })



@app.post("/api/learning-detective")
def api_learning_detective():
    """直近の解答履歴から、つまずきの原因候補と次の学習方法を分析する。"""
    data = request.get_json(silent=True) or {}
    subject_filter = str(data.get("subject", "")).strip()[:40]
    topic_filter = str(data.get("topic", "")).strip()[:80]

    conn = get_db()
    try:
        query = """
            SELECT subject, topic, question, answer, correct, feedback, created_at
            FROM attempts
            WHERE student_id=?
        """
        params = [get_student_id()]
        if subject_filter:
            query += " AND subject=?"
            params.append(subject_filter)
        if topic_filter:
            query += " AND topic=?"
            params.append(topic_filter)
        query += " ORDER BY id DESC LIMIT 30"
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    history = [dict(row) for row in rows]
    if not history:
        return jsonify({
            "has_data": False,
            "message": "分析できる回答履歴がまだありません。練習問題に回答すると、ここから捜査できます。"
        })

    history.reverse()

    # 捜査対象を1つの単元に絞り、原因分析と確認問題の対象を一致させる。
    topic_scores = {}
    for index, item in enumerate(history):
        key = (item["subject"], item["topic"])
        score = topic_scores.setdefault(key, {"incorrect": 0, "total": 0, "last_index": index})
        score["total"] += 1
        score["incorrect"] += int(not bool(item["correct"]))
        score["last_index"] = index
    target_subject, target_topic = max(
        topic_scores,
        key=lambda key: (
            topic_scores[key]["incorrect"],
            topic_scores[key]["total"],
            topic_scores[key]["last_index"]
        )
    )
    history = [
        item for item in history
        if item["subject"] == target_subject and item["topic"] == target_topic
    ]

    total = len(history)
    correct_total = sum(1 for item in history if int(item["correct"] or 0) == 1)
    accuracy = round(correct_total / total * 100)

    prompt = f"""
あなたは高校生の学習を支援する「AI学習探偵」です。
目的は、正誤を評価することではなく、回答履歴から学習上のつまずきの原因候補を慎重に推測し、次に試す学習方法を提案することです。

【分析対象の記録】
回答数: {total}
正解数: {correct_total}
正答率: {accuracy}%
履歴（古い順）:
{json.dumps(history, ensure_ascii=False)}

【分析ルール】
- 記録に書かれている事実と、AIの推測を明確に分ける。
- 根拠のない性格判断、能力判断、診断をしない。
- 原因を一つに決めつけず、必要なら複数の候補を示す。
- 記録が少ない、または根拠が弱い場合は confidence を「低」とし、「まだ判断できない」と正直に伝える。
- 連続した間違いがあっても、生徒を責めたり、怠けていると決めつけたりしない。
- 問題文や回答内容から読み取れない情報を捏造しない。
- 提案は高校生が次に実行できる具体的な行動にする。
- 記録が少ない場合は、原因を特定するための短い確認質問も提案する。
- 「改善のための学習」は最大3つ、「根拠」は最大4つにする。

次のJSONオブジェクトだけを返してください:
{{
  "diagnosis_title": "最も可能性のあるつまずきの見出し",
  "summary": "今回の分析を2〜3文で説明",
  "confidence": "低・中・高のいずれか",
  "evidence": ["履歴から確認できる事実"],
  "possible_causes": [
    {{
      "cause": "原因候補",
      "reason": "そう考えた理由",
      "confidence": "低・中・高のいずれか"
    }}
  ],
  "next_steps": ["次に取り組む具体的な学習行動"],
  "check_question": "原因を確かめるための質問。不要なら空文字"
}}
"""
    system = """
あなたは慎重で親切な高校生向け学習分析AIです。
回答履歴に基づく仮説だけを提示し、根拠がない場合は判断を保留してください。
有効なJSONオブジェクトだけを返してください。
"""
    try:
        _, raw = call_interaction(prompt, system_instruction=system)
        result = parse_json(raw)
        required = ["diagnosis_title", "summary", "confidence", "evidence",
                    "possible_causes", "next_steps", "check_question"]
        if any(key not in result for key in required):
            raise ValueError("分析結果に必要な項目がありません。")

        confidence_values = {"低", "中", "高"}
        result["confidence"] = result["confidence"] if result["confidence"] in confidence_values else "低"
        result["diagnosis_title"] = str(result["diagnosis_title"])[:120]
        result["summary"] = str(result["summary"])[:700]
        result["evidence"] = [str(x)[:240] for x in result["evidence"][:4]]
        result["possible_causes"] = [
            {
                "cause": str(x.get("cause", ""))[:120],
                "reason": str(x.get("reason", ""))[:300],
                "confidence": x.get("confidence") if x.get("confidence") in confidence_values else "低"
            }
            for x in result["possible_causes"][:3] if isinstance(x, dict)
        ]
        result["next_steps"] = [str(x)[:240] for x in result["next_steps"][:3]]
        result["check_question"] = str(result["check_question"])[:300]
        return jsonify({
            "has_data": True,
            "record_count": total,
            "accuracy": accuracy,
            "subject": target_subject,
            "topic": target_topic,
            "analysis": result
        })
    except Exception as e:
        app.logger.exception("learning detective error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500



@app.post("/api/learning-detective/question")
def api_learning_detective_question():
    """分析された原因候補を確かめるための専用問題を1問生成する。"""
    data = request.get_json(silent=True) or {}
    subject = str(data.get("subject", "")).strip()[:40]
    topic = str(data.get("topic", "")).strip()[:80]
    cause = str(data.get("cause", "")).strip()[:300]
    reason = str(data.get("reason", "")).strip()[:500]

    if not subject or not topic:
        return jsonify({"error": "教科と単元を特定できませんでした。もう一度捜査してください。"}), 400

    conn = get_db()
    try:
        rows = conn.execute(
            """
            SELECT question, answer, correct, feedback, created_at
            FROM attempts
            WHERE student_id=? AND subject=? AND topic=?
            ORDER BY id DESC
            LIMIT 10
            """,
            (get_student_id(), subject, topic)
        ).fetchall()
    finally:
        conn.close()

    history = [dict(row) for row in rows]
    if not history:
        return jsonify({"error": "この単元の解答履歴が見つかりません。"}), 404

    prompt = f"""
あなたは高校生向けのAI学習探偵です。
次の原因候補が本当に当てはまるかを確かめるため、診断用の確認問題を1問作ってください。

教科: {subject}
単元: {topic}
調査したい原因候補: {cause or "解答履歴から見つかったつまずき"}
その根拠: {reason or "直近の解答履歴"}
過去の解答履歴:
{json.dumps(history, ensure_ascii=False)}

問題作成のルール:
- 原因候補の理解ポイントを直接確かめられる問題にする。
- 過去の問題の丸写しにしない。
- 高校生が一人で取り組める、短く明確な問題にする。
- 問題文だけで解答に必要な情報がそろうようにする。
- 答えを問題文やヒントに含めない。
- 計算問題では必要な条件や単位を明記する。
- 選択式にする場合は選択肢を問題文に含める。
- 解説では、正解だけでなく、今回の原因候補をどう確認できるか説明する。

次のJSONだけを返してください:
{{
  "question": "確認問題",
  "answer": "正解",
  "hint": "答えを直接示さないヒント",
  "explanation": "考え方と、原因候補をどう確認できるかの説明",
  "focus": "この問題で確認する理解ポイント"
}}
"""
    system = """
あなたは高校生の理解度を確かめる問題を作る個別指導AIです。
問題の正確さと、指定されたつまずき原因を検証できることを最優先してください。
有効なJSONオブジェクトだけを返してください。
"""
    try:
        _, raw = call_interaction(prompt, system_instruction=system)
        question_data = parse_json(raw)
        required = ["question", "answer", "hint", "explanation", "focus"]
        if any(not str(question_data.get(key, "")).strip() for key in required):
            raise ValueError("確認問題に必要な項目がありません。")
        clean = {key: str(question_data[key]).strip()[:2000] for key in required}
        return jsonify({
            "subject": subject,
            "topic": topic,
            "cause": cause,
            "question": clean
        })
    except Exception as e:
        app.logger.exception("learning detective question error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/learning-detective/answer")
def api_learning_detective_answer():
    """確認問題を採点し、通常の学習履歴・復習データにも記録する。"""
    try:
        data = request.get_json(silent=True) or {}
        subject = str(data.get("subject", "")).strip()[:40]
        topic = str(data.get("topic", "")).strip()[:80]
        question = str(data.get("question", "")).strip()[:2000]
        correct_answer = str(data.get("correct_answer", "")).strip()[:1000]
        user_answer = str(data.get("user_answer", "")).strip()[:1000]
        focus = str(data.get("focus", "")).strip()[:300]

        if not all([subject, topic, question, correct_answer, user_answer]):
            return jsonify({"error": "採点に必要な情報が足りません。"}), 400

        result = grade_answer(subject, topic, question, correct_answer, user_answer)
        correct = bool(result.get("correct", False))
        feedback = str(result.get("feedback", ""))[:1000]
        reason = str(result.get("reason", ""))[:1000]
        try:
            level = max(0, min(5, int(result.get("mastery_level", 0))))
        except (TypeError, ValueError):
            level = 0

        update_mastery(subject, topic, level, feedback)
        conn = get_db()
        try:
            conn.execute(
                """
                INSERT INTO attempts
                (student_id, subject, topic, question, answer, correct, feedback, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    get_student_id(), subject, topic, question, user_answer,
                    int(correct), f"{feedback}\n{reason}\n確認ポイント: {focus}", utc_now()
                )
            )
            record_review_item(conn, subject, topic, question, user_answer, correct)
            conn.execute(
                """
                INSERT INTO study_logs
                (student_id, plan_id, task_id, log_date, minutes, feeling, note, created_at)
                VALUES (?, NULL, NULL, ?, 0, '', ?, ?)
                """,
                (
                    get_student_id(), japan_today(),
                    f"AI学習探偵の確認問題に回答（{'正解' if correct else '不正解'}）",
                    utc_now()
                )
            )
            conn.commit()
        finally:
            conn.close()

        return jsonify({
            "correct": correct,
            "feedback": feedback,
            "reason": reason,
            "mastery_level": level
        })
    except Exception as e:
        app.logger.exception("learning detective answer error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/reviews/<int:review_id>/generate")
def api_generate_review(review_id):
    """過去の回答や間違い方を参考に、その単元専用の復習問題を生成する。"""
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT *
            FROM review_items
            WHERE id=? AND student_id=? AND status='active'
            """,
            (review_id, get_student_id())
        ).fetchone()
        if not row:
            return jsonify({"error": "復習対象が見つかりません。"}), 404
        review = dict(row)
        history_rows = conn.execute(
            """
            SELECT question, answer, correct, feedback, created_at
            FROM attempts
            WHERE student_id=? AND subject=? AND topic=?
            ORDER BY id DESC
            LIMIT 5
            """,
            (get_student_id(), review["subject"], review["topic"])
        ).fetchall()
        history = [dict(item) for item in history_rows]
    finally:
        conn.close()

    prompt = f"""
あなたは高校生専用の個別指導教師です。
次の学習履歴を分析し、この生徒が理解し直すための復習問題を1問作ってください。

教科: {review["subject"]}
単元: {review["topic"]}
最初に取り組んだ問題: {review["first_question"]}
直近の生徒の回答: {review["last_answer"]}
直近の正誤: {"正解" if review["last_correct"] else "不正解"}
これまでの回答回数: {review["attempt_count"]}
正解回数: {review["correct_count"]}
連続正解数: {review["consecutive_correct"]}
過去の回答履歴: {json.dumps(history, ensure_ascii=False)}

作成ルール:
- 過去の問題をそのまま出さず、同じ理解ポイントを別の問題で確認する。
- 不正解なら、過去の回答やフィードバックからつまずきの原因を推測し、その原因を確かめられる問題にする。
- 正解が続いている場合は、少しだけ応用的な問題にする。
- 高校生が自力で考えられる難易度にする。
- 問題文、正解、解説、ヒントを具体的に作る。
- 正解は問題文やヒントに含めない。

JSONのみ:
{{
  "question": "復習問題",
  "answer": "正解",
  "explanation": "正解に至る考え方",
  "hint": "答えを直接示さないヒント",
  "focus": "今回確認する理解ポイント"
}}
"""
    system = "あなたは高校生のつまずきに合わせて復習問題を作る個別指導AIです。有効なJSONオブジェクトだけを返してください。"
    try:
        _, raw = call_interaction(prompt, system_instruction=system)
        generated = parse_json(raw)
        required = ["question", "answer", "explanation", "hint", "focus"]
        if any(not str(generated.get(key, "")).strip() for key in required):
            raise ValueError("生成された復習問題に必要な項目がありません。")
        generated = {key: str(generated[key]).strip()[:2000] for key in required}

        conn = get_db()
        try:
            conn.execute(
                """
                UPDATE review_items
                SET review_question=?, review_answer=?,
                    review_explanation=?, review_hint=?, review_focus=?, updated_at=?
                WHERE id=? AND student_id=?
                """,
                (
                    generated["question"], generated["answer"],
                    generated["explanation"], generated["hint"], generated["focus"],
                    utc_now(), review_id, get_student_id()
                )
            )
            conn.commit()
        finally:
            conn.close()

        return jsonify({
            "review": {
                "id": review_id,
                "subject": review["subject"],
                "topic": review["topic"],
                "question": generated["question"],
                "hint": generated["hint"],
                "focus": generated["focus"]
            }
        })
    except Exception as e:
        app.logger.exception("review generation error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.get("/api/learning-analysis")
def api_learning_analysis():
    """直近の学習傾向と苦手分野を集計し、AIの学習アドバイスを返す。"""
    student_id = get_student_id()
    conn = get_db()
    try:
        recent = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(correct), 0) AS correct_count
            FROM attempts
            WHERE student_id = ?
              AND datetime(created_at) >= datetime('now', '-7 days')
            """,
            (student_id,)
        ).fetchone()

        previous = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(correct), 0) AS correct_count
            FROM attempts
            WHERE student_id = ?
              AND datetime(created_at) >= datetime('now', '-14 days')
              AND datetime(created_at) < datetime('now', '-7 days')
            """,
            (student_id,)
        ).fetchone()

        topic_rows = conn.execute(
            """
            SELECT subject, topic, COUNT(*) AS total,
                   COALESCE(SUM(correct), 0) AS correct_count
            FROM attempts
            WHERE student_id = ?
            GROUP BY subject, topic
            ORDER BY total DESC
            """,
            (student_id,)
        ).fetchall()

        activity_row = conn.execute(
            """
            SELECT COALESCE(SUM(minutes), 0) AS study_minutes,
                   COUNT(CASE WHEN minutes > 0 THEN 1 END) AS logged_sessions
            FROM study_logs
            WHERE student_id = ?
              AND datetime(created_at) >= datetime('now', '-7 days')
            """,
            (student_id,)
        ).fetchone()

        completed_row = conn.execute(
            """
            SELECT COUNT(*) AS completed_tasks
            FROM study_tasks
            WHERE student_id = ?
              AND completed = 1
              AND completed_at IS NOT NULL
              AND datetime(completed_at) >= datetime('now', '-7 days')
            """,
            (student_id,)
        ).fetchone()
    finally:
        conn.close()

    recent_total = int(recent["total"] or 0)
    recent_correct = int(recent["correct_count"] or 0)
    previous_total = int(previous["total"] or 0)
    previous_correct = int(previous["correct_count"] or 0)
    recent_accuracy = round(recent_correct / recent_total * 100) if recent_total else None
    previous_accuracy = round(previous_correct / previous_total * 100) if previous_total else None

    topics = []
    for row in topic_rows:
        count = int(row["total"])
        correct = int(row["correct_count"])
        accuracy = round(correct / count * 100) if count else 0
        topics.append({
            "subject": row["subject"],
            "topic": row["topic"],
            "total": count,
            "correct": correct,
            "accuracy": accuracy
        })

    weak_topics = [
        item for item in topics
        if item["total"] >= 3 and item["accuracy"] < 60
    ][:5]

    mastery_weak = [
        {
            "subject": item["subject"],
            "topic": item["topic"],
            "level": item["level"]
        }
        for item in get_mastery()
        if int(item.get("level", 0)) <= 2
    ][:5]

    activity = {
        "study_minutes": int(activity_row["study_minutes"] or 0),
        "logged_sessions": int(activity_row["logged_sessions"] or 0),
        "completed_tasks": int(completed_row["completed_tasks"] or 0)
    }

    if recent_total == 0 and previous_total == 0 and not topics and not mastery_weak and activity["study_minutes"] == 0 and activity["completed_tasks"] == 0:
        return jsonify({
            "has_data": False,
            "message": "まだ分析できる学習データがありません。練習問題に回答すると、ここに学習傾向が表示されます。"
        })

    if recent_accuracy is None:
        trend = "直近7日間の回答データはまだありません"
    elif previous_accuracy is None:
        trend = "比較できる前週のデータはまだありません"
    elif recent_accuracy > previous_accuracy:
        trend = f"前週より正答率が{recent_accuracy - previous_accuracy}ポイント上がっています"
    elif recent_accuracy < previous_accuracy:
        trend = f"前週より正答率が{previous_accuracy - recent_accuracy}ポイント下がっています"
    else:
        trend = "前週と同じ正答率です"

    analysis_input = {
        "直近7日間": {"回答数": recent_total, "正解数": recent_correct, "正答率": recent_accuracy},
        "その前の7日間": {"回答数": previous_total, "正解数": previous_correct, "正答率": previous_accuracy},
        "苦手傾向が見られる分野": weak_topics,
        "理解度が低い分野": mastery_weak,
        "直近7日間の学習活動": activity
    }

    prompt = f"""
高校生の学習データを分析し、本人に向けた短いアドバイスを日本語で作成してください。
決めつけず、データから分かることと、まだ判断できないことを区別してください。
回答数が少ない場合はそのことを伝え、無理のない次の一歩を1つ提案してください。
見出しや箇条書きを使って、全体で150〜220文字程度にしてください。

学習データ:
{json.dumps(analysis_input, ensure_ascii=False, indent=2)}
"""
    try:
        _, advice = call_interaction(
            prompt,
            system_instruction="あなたは高校生を支援する学習分析AIです。責めたり、不安をあおったりせず、具体的で実行しやすい助言をしてください。"
        )
    except Exception:
        advice = "記録が増えると、より正確に傾向を確認できます。まずは苦手傾向が見られる分野を1つ選び、基礎問題から復習してみましょう。"

    return jsonify({
        "has_data": True,
        "recent": {
            "total": recent_total,
            "correct": recent_correct,
            "accuracy": recent_accuracy
        },
        "previous": {
            "total": previous_total,
            "correct": previous_correct,
            "accuracy": previous_accuracy
        },
        "trend": trend,
        "weak_topics": weak_topics,
        "mastery_weak": mastery_weak,
        "activity": activity,
        "advice": advice
    })



# ------------------------------
# 個別学習計画（日ごと）
# ------------------------------

from datetime import date
from zoneinfo import ZoneInfo


def japan_today():
    return datetime.now(ZoneInfo("Asia/Tokyo")).date().isoformat()


def record_review_item(conn, subject, topic, question, answer, correct):
    """回答結果に応じて復習間隔を調整し、復習対象を保存する。"""
    today = date.fromisoformat(japan_today())
    now = utc_now()
    student_id = get_student_id()

    existing = conn.execute(
        """
        SELECT id, consecutive_correct
        FROM review_items
        WHERE student_id=? AND subject=? AND topic=?
        """,
        (student_id, subject, topic)
    ).fetchone()

    if existing is None:
        # 初回学習後の最初の復習は翌日に設定する。
        consecutive_correct = 0
        interval_days = 1
        due_date = (today + timedelta(days=interval_days)).isoformat()
        conn.execute(
            """
            INSERT INTO review_items
            (student_id, subject, topic, first_question, last_answer,
             attempt_count, correct_count, last_correct, consecutive_correct,
             review_interval_days, due_date, last_reviewed_at, status,
             created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (
                student_id, subject, topic, str(question)[:1000],
                str(answer)[:1000], int(bool(correct)), int(bool(correct)),
                consecutive_correct, interval_days, due_date, now, now, now
            )
        )
        return

    if correct:
        consecutive_correct = int(existing["consecutive_correct"] or 0) + 1
        # 連続正解に応じて復習間隔を段階的に延ばす。
        interval_days = {1: 3, 2: 7}.get(consecutive_correct, 14)
    else:
        consecutive_correct = 0
        interval_days = 1

    due_date = (today + timedelta(days=interval_days)).isoformat()
    conn.execute(
        """
        UPDATE review_items
        SET last_answer=?,
            attempt_count=attempt_count+1,
            correct_count=correct_count+?,
            last_correct=?,
            consecutive_correct=?,
            review_interval_days=?,
            due_date=?,
            last_reviewed_at=?,
            status='active',
            updated_at=?
        WHERE id=?
        """,
        (
            str(answer)[:1000], int(bool(correct)), int(bool(correct)),
            consecutive_correct, interval_days, due_date, now, now,
            existing["id"]
        )
    )


def get_today_plan():
    conn = get_db()
    try:
        plan = conn.execute(
            "SELECT * FROM study_plans WHERE student_id = ? AND plan_date = ?",
            (get_student_id(), japan_today())
        ).fetchone()

        if plan:
            result = dict(plan)
            tasks = conn.execute(
                "SELECT * FROM study_tasks WHERE plan_id = ? ORDER BY position, id",
                (result["id"],)
            ).fetchall()
            result["tasks"] = [dict(row) for row in tasks]
        else:
            result = {
                "daily_goal": "",
                "available_minutes": 0,
                "tasks": []
            }

        # 今日までに復習予定日を迎えた単元を、今日の計画に追加表示する。
        due_reviews = conn.execute(
            """
            SELECT id, subject, topic, due_date, attempt_count,
                   correct_count, consecutive_correct, review_question
            FROM review_items
            WHERE student_id = ? AND status = 'active' AND due_date <= ?
            ORDER BY due_date ASC, consecutive_correct ASC, id ASC
            LIMIT 20
            """,
            (get_student_id(), japan_today())
        ).fetchall()
        result["review_tasks"] = [dict(row) for row in due_reviews]
        return result
    finally:
        conn.close()


def validate_plan_tasks(tasks, total_minutes):
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("AIが学習タスクを作成できませんでした。もう一度お試しください。")
    clean = []
    for i, task in enumerate(tasks[:10]):
        if not isinstance(task, dict):
            continue
        title = str(task.get("title", "")).strip()[:100]
        if not title:
            continue
        try:
            minutes = int(task.get("duration_minutes", 10))
        except (TypeError, ValueError):
            minutes = 10
        minutes = max(5, min(120, minutes))
        clean.append({
            "position": i + 1,
            "subject": str(task.get("subject", "")).strip()[:30],
            "topic": str(task.get("topic", "")).strip()[:80],
            "title": title,
            "description": str(task.get("description", "")).strip()[:500],
            "duration_minutes": minutes,
            "task_type": str(task.get("task_type", "study")).strip()[:30] or "study",
            "target_questions": max(0, min(30, int(task.get("target_questions", 0) or 0)))
        })
    if not clean:
        raise ValueError("有効な学習タスクがありませんでした。")
    # AIが時間を大幅に超過させないよう、合計時間を上限内に収める
    remaining = max(5, int(total_minutes))
    limited = []
    for task in clean:
        if remaining <= 0:
            break
        task = dict(task)
        task["duration_minutes"] = min(task["duration_minutes"], remaining)
        if task["duration_minutes"] > 0:
            limited.append(task)
            remaining -= task["duration_minutes"]
    return limited


def make_plan_with_ai(available_minutes, daily_goal=""):
    student = get_student()
    mastery = get_mastery()
    suggestions = get_learning_suggestions()
    attempts = get_attempts(limit=30)
    recent = get_recent_messages(limit=10)
    prompt = f"""
高校生のための「今日1日分」の学習計画を作成してください。

プロフィール:
{json.dumps(student, ensure_ascii=False)}
今日使える学習時間: {available_minutes}分
今日の希望・目標: {daily_goal or '特になし'}
理解度データ:
{json.dumps(mastery, ensure_ascii=False)}
復習おすすめ:
{json.dumps(suggestions, ensure_ascii=False)}
最近の問題結果:
{json.dumps(attempts, ensure_ascii=False)}
最近の会話:
{json.dumps(recent, ensure_ascii=False)}

条件:
- 合計時間は今日使える学習時間以内にする。
- 1タスクは原則5〜30分程度にし、短く取り組みやすくする。
- 苦手分野や理解度の低い分野を優先しつつ、必要なら新しい学習も入れる。
- 集中が続きやすいよう、学習内容を具体的な小さな行動に分ける。
- 休憩を入れる場合は task_type を break にする。
- 問題演習タスクには target_questions に問題数を設定する（例: 3問なら3）。それ以外は0にする。
- 目標が未設定でも無理のない計画を作る。

次のJSONだけを返してください。
{{
  "daily_goal": "今日の短い目標",
  "tasks": [
    {{"subject":"数学","topic":"二次関数","title":"基本問題を3問解く","description":"教科書の例題を確認してから取り組む","duration_minutes":15,"task_type":"study","target_questions":3}}
  ]
}}
"""
    system = "あなたは高校生向けの学習コーチです。無理のない具体的な計画を作り、有効なJSONだけを返してください。"
    _, raw = call_interaction(prompt, system_instruction=system)
    data = parse_json(raw)
    goal = str(data.get("daily_goal", daily_goal or "今日の学習に取り組む")).strip()[:200]
    tasks = validate_plan_tasks(data.get("tasks"), available_minutes)
    return goal, tasks


def save_plan(plan_date, goal, available_minutes, tasks):
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM study_plans WHERE student_id = ? AND plan_date = ?",
            (get_student_id(), plan_date)
        ).fetchone()
        if existing:
            plan_id = existing["id"]
            conn.execute(
                "UPDATE study_plans SET daily_goal=?, available_minutes=?, status='active', updated_at=? WHERE id=?",
                (goal, available_minutes, utc_now(), plan_id)
            )
            conn.execute(
                "DELETE FROM study_task_materials WHERE task_id IN (SELECT id FROM study_tasks WHERE plan_id = ?)",
                (plan_id,)
            )
            conn.execute("DELETE FROM study_tasks WHERE plan_id = ?", (plan_id,))
        else:
            cur = conn.execute(
                "INSERT INTO study_plans(student_id, plan_date, daily_goal, available_minutes, status, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', ?, ?)",
                (get_student_id(), plan_date, goal, available_minutes, utc_now(), utc_now())
            )
            plan_id = cur.lastrowid
        for task in tasks:
            conn.execute(
                """INSERT INTO study_tasks
                (plan_id, student_id, position, subject, topic, title, description, duration_minutes, task_type, target_questions)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (plan_id, get_student_id(), task["position"], task["subject"], task["topic"],
                 task["title"], task["description"], task["duration_minutes"], task["task_type"], task["target_questions"])
            )
        conn.commit()
        return plan_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@app.get("/api/study-plan/today")
def study_plan_today():
    plan = get_today_plan()
    return jsonify({"plan": plan, "date": japan_today()})


@app.post("/api/study-plan/generate")
def study_plan_generate():
    try:
        data = request.get_json(silent=True) or {}
        try:
            minutes = int(data.get("available_minutes", 30))
        except (TypeError, ValueError):
            return jsonify({"error": "学習時間は数字で入力してください。"}), 400
        if not 10 <= minutes <= 300:
            return jsonify({"error": "学習時間は10〜300分の範囲で設定してください。"}), 400
        daily_goal = str(data.get("daily_goal", "")).strip()[:200]
        goal, tasks = make_plan_with_ai(minutes, daily_goal)
        save_plan(japan_today(), goal, minutes, tasks)
        return jsonify({"plan": get_today_plan()})
    except Exception as e:
        app.logger.exception("study plan generation error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


def normalize_task_material(data):
    if not isinstance(data, dict):
        raise ValueError("AIが教材を正しく作成できませんでした。")

    key_points = data.get("key_points", [])
    if not isinstance(key_points, list):
        key_points = []

    material = {
        "title": str(data.get("title", "今回の学習")).strip()[:120],
        "explanation": str(data.get("explanation", "")).strip()[:3000],
        "key_points": [str(x).strip()[:300] for x in key_points[:8] if str(x).strip()],
        "question": str(data.get("question", "")).strip()[:2000],
        "answer": str(data.get("answer", "")).strip()[:1000],
        "hint": str(data.get("hint", "")).strip()[:1000],
        "difficulty": str(data.get("difficulty", "基礎")).strip()[:30],
        "review_material": str(data.get("review_material", "")).strip()[:2000],
    }

    if not material["explanation"] or not material["question"] or not material["answer"]:
        raise ValueError("教材に必要な情報が不足しています。もう一度お試しください。")
    return material


def public_task_material(material):
    # 正解はサーバー側に保持し、ブラウザには返さない
    return {key: value for key, value in material.items() if key != "answer"}


def generate_first_task_material(task):
    mastery = [
        item for item in get_mastery()
        if item.get("subject") == task["subject"] and item.get("topic") == task["topic"]
    ]
    attempts = [
        item for item in get_attempts(limit=30)
        if item.get("subject") == task["subject"] and item.get("topic") == task["topic"]
    ][:10]

    prompt = f"""
高校生向けの個別学習教材を1セット作ってください。

【今回の学習タスク】
教科: {task["subject"]}
単元: {task["topic"]}
タスク名: {task["title"]}
説明: {task["description"]}
予定時間: {task["duration_minutes"]}分

【この生徒の理解度】
{json.dumps(mastery, ensure_ascii=False)}
【この生徒の最近の回答】
{json.dumps(attempts, ensure_ascii=False)}

生徒が自分で考えられるよう、短い解説のあとに最初の問題を1問出してください。
過去の間違いがある場合は、その弱点を意識した内容にしてください。
問題の答えはJSONのanswerに入れ、画面では最初に表示しない前提です。
高校生に分かる簡単な日本語を使ってください。

JSONのみ:
{{
  "title": "今回の学習テーマ",
  "explanation": "最初に読む短い解説",
  "key_points": ["重要ポイント1", "重要ポイント2"],
  "question": "最初の問題",
  "answer": "正解",
  "hint": "考えるためのヒント",
  "difficulty": "基礎"
}}
"""
    system = "あなたは高校生専用の個別指導教師です。有効なJSONオブジェクトだけを返してください。"
    _, raw = call_interaction(prompt, system_instruction=system)
    return normalize_task_material(parse_json(raw))


def evaluate_task_answer_and_create_next(task, material, user_answer):
    mastery = [
        item for item in get_mastery()
        if item.get("subject") == task["subject"] and item.get("topic") == task["topic"]
    ]
    attempts = [
        item for item in get_attempts(limit=30)
        if item.get("subject") == task["subject"] and item.get("topic") == task["topic"]
    ][:10]

    prompt = f"""
高校生の回答を評価し、その結果に合わせた次の教材を作成してください。

【学習タスク】
教科: {task["subject"]}
単元: {task["topic"]}
タスク名: {task["title"]}

【現在の教材】
{json.dumps(material, ensure_ascii=False)}
【生徒の回答】
{user_answer}
【現在の理解度】
{json.dumps(mastery, ensure_ascii=False)}
【最近の回答履歴】
{json.dumps(attempts, ensure_ascii=False)}

次の方針で判断してください。
- 間違えた場合: どこを勘違いしたかをやさしく説明し、次の問題とは別に復習教材を必ず作る。復習教材には原因、短い解説、重要ポイント、確認用ミニ例題を含める。
- 正解した場合: 短く肯定し、理解が進んでいれば少しだけ難しい問題に進む。
- 同じ間違いが続いている場合: 問題を増やすだけでなく、説明の切り口を変える。
- 次の教材も同じ教科・単元の学習目標に沿わせる。
- answerには次の問題の正解を入れる。画面では最初に表示しない。

JSONのみ:
{{
  "correct": true,
  "feedback": "生徒への短い声かけ",
  "reason": "正誤の理由と理解してほしいポイント",
  "mastery_level": 0,
  "review_material": "不正解の場合は原因・解説・重要ポイント・確認用ミニ例題を含む復習教材。正解の場合は空文字。",
  "next_material": {{
    "title": "次の学習テーマ",
    "explanation": "今回の回答に合わせた解説",
    "key_points": ["重要ポイント"],
    "question": "次の問題",
    "answer": "正解",
    "hint": "ヒント",
    "difficulty": "基礎"
  }}
}}
mastery_levelは0〜5の整数、correctはtrueまたはfalseです。
"""
    system = "あなたは回答内容から理解度を判断する高校生向け個別指導AIです。有効なJSONだけを返してください。"
    _, raw = call_interaction(prompt, system_instruction=system)
    result = parse_json(raw)

    correct_value = result.get("correct", False)
    if isinstance(correct_value, str):
        correct_value = correct_value.strip().lower() in ("true", "1", "yes")
    result["correct"] = bool(correct_value)

    try:
        result["mastery_level"] = max(0, min(5, int(result.get("mastery_level", 0))))
    except (TypeError, ValueError):
        result["mastery_level"] = 0

    result["feedback"] = str(result.get("feedback", "")).strip()[:1000]
    result["reason"] = str(result.get("reason", "")).strip()[:2000]
    result["review_material"] = str(result.get("review_material", "")).strip()[:2000]
    result["next_material"] = normalize_task_material(result.get("next_material"))
    return result


@app.post("/api/study-task/<int:task_id>/start")
def study_task_start(task_id):
    try:
        conn = get_db()
        try:
            task_row = conn.execute(
                "SELECT * FROM study_tasks WHERE id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
            if not task_row:
                return jsonify({"error": "学習タスクが見つかりません。"}), 404
            task = dict(task_row)
            if task["task_type"] == "break":
                return jsonify({"error": "休憩タスクには学習教材はありません。"}), 400

            saved = conn.execute(
                "SELECT material_json FROM study_task_materials WHERE task_id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
        finally:
            conn.close()

        if saved:
            material = normalize_task_material(json.loads(saved["material_json"]))
        else:
            material = generate_first_task_material(task)
            conn = get_db()
            try:
                conn.execute(
                    """
                    INSERT INTO study_task_materials
                    (task_id, student_id, material_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(task_id) DO UPDATE SET
                        student_id=excluded.student_id,
                        material_json=excluded.material_json,
                        updated_at=excluded.updated_at
                    """,
                    (task_id, get_student_id(), json.dumps(material, ensure_ascii=False), utc_now(), utc_now())
                )
                conn.commit()
            finally:
                conn.close()

        progress_conn = get_db()
        try:
            progress_row = progress_conn.execute(
                "SELECT answered_count FROM study_task_progress WHERE task_id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
            progress = dict(progress_row) if progress_row else {"answered_count": 0}
        finally:
            progress_conn.close()
        return jsonify({"task": task, "material": public_task_material(material), "progress": progress})
    except Exception as e:
        app.logger.exception("study task start error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/study-task/<int:task_id>/answer")
def study_task_answer(task_id):
    try:
        data = request.get_json(silent=True) or {}
        user_answer = str(data.get("user_answer", "")).strip()
        if not user_answer:
            return jsonify({"error": "回答を入力してください。"}), 400

        conn = get_db()
        try:
            task_row = conn.execute(
                "SELECT * FROM study_tasks WHERE id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
            if not task_row:
                return jsonify({"error": "学習タスクが見つかりません。"}), 404
            task = dict(task_row)

            material_row = conn.execute(
                "SELECT material_json FROM study_task_materials WHERE task_id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
            if not material_row:
                return jsonify({"error": "教材が見つかりません。先に学習を開始してください。"}), 400
            material = normalize_task_material(json.loads(material_row["material_json"]))
        finally:
            conn.close()

        result = evaluate_task_answer_and_create_next(task, material, user_answer)
        next_material = result["next_material"]
        next_material["review_material"] = result["review_material"]
        feedback = result["feedback"]
        reason = result["reason"]
        level = result["mastery_level"]
        correct = result["correct"]

        update_mastery(task["subject"], task["topic"], level, feedback)

        conn = get_db()
        try:
            conn.execute(
                """
                INSERT INTO attempts
                (student_id, subject, topic, question, answer, correct, feedback, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    get_student_id(), task["subject"], task["topic"],
                    material["question"], user_answer, int(correct),
                    f"{feedback}\\n{reason}", utc_now()
                )
            )
            record_review_item(
                conn, task["subject"], task["topic"],
                material["question"], user_answer, correct
            )
            conn.execute(
                """
                UPDATE study_task_materials
                SET material_json=?, updated_at=?
                WHERE task_id=? AND student_id=?
                """,
                (json.dumps(next_material, ensure_ascii=False), utc_now(), task_id, get_student_id())
            )
            conn.execute(
                """
                INSERT INTO study_task_progress(task_id, student_id, answered_count, updated_at)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    answered_count=study_task_progress.answered_count+1,
                    updated_at=excluded.updated_at
                """,
                (task_id, get_student_id(), utc_now())
            )
            conn.execute(
                """
                INSERT INTO study_logs
                (student_id, plan_id, task_id, log_date, minutes, feeling, note, created_at)
                VALUES (?, ?, ?, ?, 0, '', ?, ?)
                """,
                (
                    get_student_id(), task.get("plan_id"), task_id, japan_today(),
                    f"{task['subject']}・{task['topic']}の学習問題に回答（{'正解' if correct else '不正解'}）",
                    utc_now()
                )
            )
            conn.commit()
        finally:
            conn.close()

        progress_conn = get_db()
        try:
            progress_row = progress_conn.execute(
                "SELECT answered_count FROM study_task_progress WHERE task_id=? AND student_id=?",
                (task_id, get_student_id())
            ).fetchone()
            progress = dict(progress_row) if progress_row else {"answered_count": 0}
        finally:
            progress_conn.close()

        return jsonify({
            "correct": correct,
            "feedback": feedback,
            "reason": reason,
            "mastery_level": level,
            "review_material": result["review_material"],
            "material": public_task_material(next_material),
            "progress": progress
        })
    except Exception as e:
        app.logger.exception("study task answer error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500



@app.get("/api/study-task/<int:task_id>/progress")
def study_task_progress_get(task_id):
    conn = get_db()
    try:
        task = conn.execute(
            "SELECT id FROM study_tasks WHERE id=? AND student_id=?",
            (task_id, get_student_id())
        ).fetchone()
        if not task:
            return jsonify({"error": "学習タスクが見つかりません。"}), 404
        row = conn.execute(
            "SELECT answered_count FROM study_task_progress WHERE task_id=? AND student_id=?",
            (task_id, get_student_id())
        ).fetchone()
        progress = dict(row) if row else {"answered_count": 0}
        return jsonify({"progress": progress})
    finally:
        conn.close()


@app.post("/api/study-plan/task/complete")
def study_plan_task_complete():
    data = request.get_json(silent=True) or {}
    try:
        task_id = int(data.get("task_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "タスクIDが正しくありません。"}), 400
    completed = bool(data.get("completed", True))
    conn = get_db()
    try:
        task_row = conn.execute(
            "SELECT * FROM study_tasks WHERE id=? AND student_id=?",
            (task_id, get_student_id())
        ).fetchone()
        if not task_row:
            return jsonify({"error": "タスクが見つかりません。"}), 404
        task = dict(task_row)
        was_completed = bool(task["completed"])
        cur = conn.execute(
            "UPDATE study_tasks SET completed=?, completed_at=? WHERE id=? AND student_id=?",
            (1 if completed else 0, utc_now() if completed else None, task_id, get_student_id())
        )
        if completed and not was_completed:
            conn.execute(
                """
                INSERT INTO study_logs
                (student_id, plan_id, task_id, log_date, minutes, feeling, note, created_at)
                VALUES (?, ?, ?, ?, 0, '', ?, ?)
                """,
                (
                    get_student_id(), task.get("plan_id"), task_id, japan_today(),
                    f"{task['subject']}・{task['topic']}の学習タスクを完了",
                    utc_now()
                )
            )
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "タスクが見つかりません。"}), 404
    finally:
        conn.close()
    return jsonify({"plan": get_today_plan()})


@app.post("/api/study-plan/log")
def study_plan_log():
    data = request.get_json(silent=True) or {}
    try:
        minutes = int(data.get("minutes", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "学習時間は数字で入力してください。"}), 400
    if not 0 <= minutes <= 600:
        return jsonify({"error": "学習時間は0〜600分で入力してください。"}), 400
    feeling = str(data.get("feeling", "")).strip()[:30]
    note = str(data.get("note", "")).strip()[:500]
    plan = get_today_plan()
    conn = get_db()
    try:
        conn.execute(
            "INSERT INTO study_logs(student_id, plan_id, log_date, minutes, feeling, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (get_student_id(), plan.get("id") if plan else None, japan_today(), minutes, feeling, note, utc_now())
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


def create_revision_with_ai(plan):
    completed = [t for t in plan["tasks"] if t["completed"]]
    pending = [t for t in plan["tasks"] if not t["completed"]]
    conn = get_db()
    try:
        logs = conn.execute(
            "SELECT minutes, feeling, note, created_at FROM study_logs WHERE student_id=? AND log_date=? ORDER BY id DESC LIMIT 10",
            (get_student_id(), japan_today())
        ).fetchall()
    finally:
        conn.close()
    prompt = f"""
高校生の今日の学習計画を、現在の状況に合わせて見直す案を作ってください。
元の計画: {json.dumps(plan, ensure_ascii=False)}
完了したタスク: {json.dumps(completed, ensure_ascii=False)}
未完了タスク: {json.dumps(pending, ensure_ascii=False)}
今日の学習記録: {json.dumps([dict(x) for x in logs], ensure_ascii=False)}

負担が大きい場合はタスク数や時間を減らし、遅れている場合も責めずに現実的な計画にしてください。
完了済みの内容はtasksに含めず、これから取り組むタスクだけを返してください。
合計時間は元の今日の学習時間の範囲内にしてください。
JSONのみ:
{{"reason":"変更する理由","tasks":[{{"subject":"英語","topic":"現在完了","title":"例文を2つ確認する","description":"意味と形を確認する","duration_minutes":10,"task_type":"study"}}]}}
"""
    system = "あなたは生徒の負担と継続しやすさを重視する学習コーチです。有効なJSONだけを返してください。"
    _, raw = call_interaction(prompt, system_instruction=system)
    data = parse_json(raw)
    tasks = validate_plan_tasks(data.get("tasks"), plan["available_minutes"])
    reason = str(data.get("reason", "今日の状況に合わせて計画を調整します。")).strip()[:500]
    return reason, tasks


@app.post("/api/study-plan/revise")
def study_plan_revise():
    try:
        plan = get_today_plan()
        if not plan or not plan.get("id"):
            return jsonify({"error": "先に今日の学習計画を作成してください。"}), 400
        reason, tasks = create_revision_with_ai(plan)
        conn = get_db()
        try:
            cur = conn.execute(
                "INSERT INTO plan_revisions(student_id, plan_id, proposed_tasks, reason, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
                (get_student_id(), plan["id"], json.dumps(tasks, ensure_ascii=False), reason, utc_now())
            )
            revision_id = cur.lastrowid
            conn.commit()
        finally:
            conn.close()
        return jsonify({"revision": {"id": revision_id, "reason": reason, "tasks": tasks}})
    except Exception as e:
        app.logger.exception("study plan revision error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500


@app.post("/api/study-plan/revise/<int:revision_id>/approve")
def study_plan_revision_approve(revision_id):
    conn = get_db()
    try:
        revision = conn.execute(
            "SELECT * FROM plan_revisions WHERE id=? AND student_id=? AND status='pending'",
            (revision_id, get_student_id())
        ).fetchone()
        if not revision:
            return jsonify({"error": "承認待ちの変更案が見つかりません。"}), 404
        tasks = validate_plan_tasks(json.loads(revision["proposed_tasks"]), 300)
        # 変更案を承認したら、未完了タスクを差し替える。完了済みタスクは残す。
        conn.execute(
            "DELETE FROM study_task_materials WHERE task_id IN (SELECT id FROM study_tasks WHERE plan_id=? AND completed=0)",
            (revision["plan_id"],)
        )
        conn.execute("DELETE FROM study_tasks WHERE plan_id=? AND completed=0", (revision["plan_id"],))
        max_pos = conn.execute("SELECT COALESCE(MAX(position),0) AS n FROM study_tasks WHERE plan_id=?", (revision["plan_id"],)).fetchone()["n"]
        for i, task in enumerate(tasks, start=1):
            conn.execute(
                """INSERT INTO study_tasks
                (plan_id, student_id, position, subject, topic, title, description, duration_minutes, task_type, target_questions)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (revision["plan_id"], get_student_id(), max_pos+i, task["subject"], task["topic"], task["title"],
                 task["description"], task["duration_minutes"], task["task_type"], task["target_questions"])
            )
        conn.execute("UPDATE plan_revisions SET status='approved', decided_at=? WHERE id=?", (utc_now(), revision_id))
        conn.execute("UPDATE study_plans SET updated_at=? WHERE id=?", (utc_now(), revision["plan_id"]))
        conn.commit()
    except Exception as e:
        conn.rollback()
        app.logger.exception("approve revision error")
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    finally:
        conn.close()
    return jsonify({"plan": get_today_plan()})


@app.post("/api/study-plan/revise/<int:revision_id>/reject")
def study_plan_revision_reject(revision_id):
    conn = get_db()
    try:
        cur = conn.execute(
            "UPDATE plan_revisions SET status='rejected', decided_at=? WHERE id=? AND student_id=? AND status='pending'",
            (utc_now(), revision_id, get_student_id())
        )
        conn.commit()
        if cur.rowcount == 0:
            return jsonify({"error": "承認待ちの変更案が見つかりません。"}), 404
    finally:
        conn.close()
    return jsonify({"ok": True})


if __name__ == "__main__":
    print(f"使用モデル: {MODEL}")
    print("AI家庭教師サーバーを起動します。")
    app.run(debug=True, host="127.0.0.1", port=5000)

# GitDoc自動更新テスト

# PC2からの編集テスト