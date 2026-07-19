from flask import Flask, request, jsonify, send_from_directory, send_file
from flask_cors import CORS
import os, fitz, base64, cv2, numpy as np, json, io, re, time, gc
from groq import Groq
from httpx import Timeout
from werkzeug.utils import secure_filename
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import letter
from dotenv import load_dotenv
from PIL import Image
import pandas as pd
import random
load_dotenv()

print("=== Starting ScriptSense AI Backend - TF-IDF Only ===")

app = Flask(__name__, static_folder='public', static_url_path='')
CORS(app)
UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

GROQ_KEYS = [
    os.getenv("GROQ_API_KEY_1"),
    os.getenv("GROQ_API_KEY_2"),
    os.getenv("GROQ_API_KEY_3")
]
GROQ_KEYS = [k for k in GROQ_KEYS if k]

if not GROQ_KEYS:
    raise Exception("No GROQ_API_KEY found in.env file")

print(f"=== Loaded {len(GROQ_KEYS)} Groq Keys ===")

current_key_index = 0

def get_next_groq_client():
    global current_key_index
    key = GROQ_KEYS[current_key_index]
    current_key_index = (current_key_index + 1) % len(GROQ_KEYS)
    return Groq(api_key=key, timeout=Timeout(180.0, connect=20.0))

# SBERT পুরো বাদ। কোন Model Load হবে না।
print("=== No SBERT - Using TF-IDF Only ===")

# Config
IMAGE_DPI = 100
IMAGE_MAX_WIDTH = 1000
IMAGE_QUALITY = 45
MAX_RETRIES = 2
RETRY_WAIT = 60
PAGE_COOLDOWN = 12
BATCH_COOLDOWN = 20
MAX_TOKENS_OCR = 2500
MAX_PAGES_PER_SCRIPT = 30

VISION_MODELS = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-3.1-8b-instant"]

def call_groq_with_fallback(messages, model_list, max_tokens, is_json=False):
    last_error = None
    for key_idx in range(len(GROQ_KEYS)):
        groq_client = get_next_groq_client()
        for model_name in model_list:
            for attempt in range(MAX_RETRIES):
                try:
                    print(f"=== Key {key_idx+1}/{len(GROQ_KEYS)}, Model: {model_name}, Attempt {attempt+1} ===")
                    response = groq_client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        response_format={"type": "json_object"} if is_json else None,
                        temperature=0.0 if is_json else 0.7,
                        max_tokens=max_tokens
                    )
                    print(f"=== Success with Key {key_idx+1}, Model: {model_name} ===")
                    return response
                except Exception as e:
                    error_str = str(e)
                    last_error = e
                    print(f"=== Error: {error_str[:150]} ===")
                    if 'rate_limit_exceeded' in error_str or 'Rate limit reached' in error_str:
                        print(f"=== Rate limit on Key {key_idx+1}. Switching to next key ===")
                        time.sleep(5)
                        break
                    if 'decommissioned' in error_str or 'model_not_found' in error_str:
                        print(f"=== Model {model_name} not available ===")
                        break
                    if attempt < MAX_RETRIES - 1:
                        time.sleep(3)
                        continue
                    else:
                        break
        print(f"=== All models failed with Key {key_idx+1}, trying next key ===")
        time.sleep(3)
    raise Exception(f"All keys and models failed. Last error: {last_error}")

def clean_text(text):
    text = re.sub(r'[^\w\s\.\?,:;\-\(\)\/\*\+=]', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text

def dynamic_segment(text):
    text = clean_text(text)
    q_pattern = r'(?:^|\n)\s*(?:Q(?:uestion)?\s*)?(\d+)[\.\)\:]?\s*'
    parts = re.split(q_pattern, text, flags=re.IGNORECASE | re.MULTILINE)
    questions = {}
    if len(parts) > 2:
        for i in range(1, len(parts), 2):
            q_num = parts[i].strip()
            q_ans = parts[i+1].strip() if i+1 < len(parts) else ""
            if len(q_ans) > 10:
                questions[f"Q{q_num}"] = q_ans
    else:
        paras = [p.strip() for p in text.split('\n\n') if len(p.strip()) > 30]
        if len(paras) > 1:
            for i, chunk in enumerate(paras, 1):
                questions[f"Part{i}"] = chunk
        else:
            questions["FullAnswer"] = text
    return questions

def extract_keywords(text, top_n=15):
    if not text or len(text.split()) < 5:
        return []
    try:
        vec = TfidfVectorizer(stop_words='english', ngram_range=(1,2), max_features=top_n)
        vec.fit([text.lower()])
        keywords = vec.get_feature_names_out()
        return list(keywords)
    except:
        return []

def keyword_score(s_ans, m_ans):
    if not s_ans or not m_ans: return 0
    model_keywords = extract_keywords(m_ans, top_n=20)
    if not model_keywords:
        return 0
    s_lower = s_ans.lower()
    found = sum(1 for kw in model_keywords if kw in s_lower)
    score = found / len(model_keywords)
    return min(1.0, score)

def semantic_score(s_ans, m_ans):
    """TF-IDF Based Semantic Score - No SBERT"""
    if not s_ans or not m_ans: return 0
    try:
        vec = TfidfVectorizer(stop_words='english', ngram_range=(1,3))
        tfidf = vec.fit_transform([m_ans, s_ans])
        score = cosine_similarity(tfidf[0:1], tfidf[1:2])[0][0]
        return float(score)
    except:
        return 0

def rubric_score(s_ans, m_ans):
    if not s_ans: return 0
    ratio = min(len(s_ans) / max(len(m_ans), 1), 1.0)
    return 0.7 if ratio > 0.3 else ratio * 2

def generate_feedback_from_scores(result, student_ans):
    marks = result['marks']
    max_marks = result.get('max_marks', 10)
    percent = (marks / max_marks) * 100
    k = result['breakdown']['keyword']
    s = result['breakdown']['semantic']
    r = result['breakdown']['rubric']

    parts = []

    if k >= 0.8:
        parts.append(random.choice(["All key terms covered", "No major points missed", "Keywords used correctly"]))
    elif k >= 0.5:
        parts.append(random.choice(["Few important terms missing", "Add more key points", "Coverage is partial"]))
    else:
        parts.append(random.choice(["Most keywords are missing", "Answer lacks core terminology", "Revise for key terms"]))

    if s >= 0.85:
        parts.append(random.choice(["Content matches well", "Answer is relevant", "Good alignment with model"]))
    elif s >= 0.6:
        parts.append(random.choice(["Partially relevant answer", "Some concepts match", "Needs better alignment"]))
    else:
        parts.append(random.choice(["Answer doesn't match question", "Content is off-topic", "Revisit the chapter"]))

    if r < 0.4:
        parts.append(random.choice(["Answer is too short", "Include examples", "Elaborate your points"]))

    if percent >= 90:
        parts.append(random.choice(["Excellent work", "Perfect answer", "Well written"]))
    elif percent >= 70:
        parts.append(random.choice(["Good job", "Solid answer", "Minor improvements needed"]))
    elif percent >= 40:
        parts.append(random.choice(["Average attempt", "Needs more practice", "Can do better"]))
    else:
        parts.append(random.choice(["Needs significant improvement", "Study the topic again", "Unsatisfactory"]))

    final_parts = parts[:3]
    random.shuffle(final_parts)
    return ". ".join(final_parts)

def calculate_final_score(s_ans, m_ans, max_marks):
    k = keyword_score(s_ans, m_ans)
    s = semantic_score(s_ans, m_ans)
    r = rubric_score(s_ans, m_ans)
    final_sim = 0.4*k + 0.5*s + 0.1*r
    marks = round(final_sim * max_marks)

    breakdown = {"keyword": round(k,2), "semantic": round(s,2), "rubric": round(r,2), "final": round(final_sim,2)}

    feedback = generate_feedback_from_scores({
        "marks": marks,
        "max_marks": max_marks,
        "breakdown": breakdown
    }, s_ans)

    return {"marks": marks, "breakdown": breakdown, "feedback": feedback}

def match_questions(model_q, student_q):
    """TF-IDF Based Question Matching - No SBERT"""
    matches = {}
    if not model_q or not student_q:
        return matches

    for m_q_num, m_ans in model_q.items():
        best_match = None
        best_score = 0
        for s_q_num, s_ans in student_q.items():
            try:
                vec = TfidfVectorizer(stop_words='english')
                tfidf = vec.fit_transform([m_ans, s_ans])
                score = cosine_similarity(tfidf[0:1], tfidf[1:2])[0][0]
                if score > best_score:
                    best_score = score
                    best_match = s_q_num
            except:
                continue

        if best_score > 0.15:
            matches[m_q_num] = {"student_part": best_match, "similarity": best_score}
        else:
            matches[m_q_num] = {"student_part": None, "similarity": 0}
    return matches

def calculate_dynamic_score(model_answer, student_transcription, max_marks):
    model_q = dynamic_segment(model_answer)
    student_q = dynamic_segment(student_transcription)
    print(f"=== Model Questions: {list(model_q.keys())} ===")
    print(f"=== Student Parts: {list(student_q.keys())} ===")
    if not model_q:
        return {"marks_obtained": 0, "error": "Model answer has no content"}
    per_q_marks = max_marks / len(model_q)
    matches = match_questions(model_q, student_q)
    total_marks = 0
    details = []
    for m_q_num, m_ans in model_q.items():
        match_info = matches.get(m_q_num, {"student_part": None, "similarity": 0})
        if match_info["student_part"]:
            s_ans = student_q[match_info["student_part"]]
            scores = calculate_final_score(s_ans, m_ans, per_q_marks)
            scores["matched_with"] = match_info["student_part"]
            scores["match_similarity"] = round(match_info["similarity"], 2)
            scores["model_keywords"] = extract_keywords(m_ans, top_n=10)
        else:
            scores = {"marks": 0, "breakdown": {"keyword": 0, "semantic": 0, "rubric": 0, "final": 0}, "matched_with": "None", "match_similarity": 0, "feedback": "No matching answer found"}
        total_marks += scores["marks"]
        details.append({"question": m_q_num, **scores})

    total_marks = round(total_marks)
    return {"marks_obtained": total_marks, "max_marks": max_marks, "question_wise": details}

OCR_PROMPT_EXTRACT = """You are an expert OCR system. Extract 3 things from this exam answer sheet:

1. ROLL_NO: Look for "Roll", "Roll No", "Roll Number", "Reg No", "Regn No" followed by numbers
2. NAME: Look for "Name", "Student Name", "Candidate Name" followed by text
3. TRANSCRIPTION: Transcribe EVERY SINGLE handwritten word from this page.

CRITICAL RULES FOR 100% ACCURACY:
1. Read every line from top to bottom, left to right
2. If Roll or Name not found on this page, return "NOT_FOUND" - don't guess
3. For transcription:
   - Transcribe ALL text including Q1, Q2, 1., 2., a), b)
   - Keep exact line breaks using \n
   - Include all numbers, equations, diagrams description
   - Don't summarize or skip words
   - If word unclear, write [unclear] but don't skip
4. Output complete text from this page only
5. Ignore only printed headers like "Page X", school stamp

Return JSON: {"roll_no": "...", "name": "...", "transcription": "..."}

Begin extraction now:"""

def extract_info_from_pdf(script_path):
    all_transcriptions = []
    roll_no = "NOT_FOUND"
    name = "NOT_FOUND"

    with fitz.open(script_path) as doc:
        total_pages = len(doc)
        print(f"=== Total Pages in PDF: {total_pages} ===")

        if total_pages > MAX_PAGES_PER_SCRIPT:
            raise Exception(f"PDF has {total_pages} pages. Maximum allowed is {MAX_PAGES_PER_SCRIPT}")

        for i in range(total_pages):
            print(f"\n=== Processing Page {i+1}/{total_pages} ===")
            page = doc[i]
            pix = page.get_pixmap(dpi=IMAGE_DPI, colorspace=fitz.csRGB)
            img_data = pix.tobytes("png")
            img = Image.open(io.BytesIO(img_data))
            if img.width > IMAGE_MAX_WIDTH:
                ratio = IMAGE_MAX_WIDTH / img.width
                new_size = (IMAGE_MAX_WIDTH, int(img.height * ratio))
                img = img.resize(new_size, Image.Resampling.LANCZOS)
            img_path = f"{script_path}_{i}.jpg"
            img.save(img_path, "JPEG", quality=IMAGE_QUALITY, optimize=True)
            with open(img_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            image_part = {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
            os.remove(img_path)
            print(f"=== Page {i+1} compressed, size: {len(b64)//1024}KB ===")

            messages = [{"role": "user", "content": [{"type": "text", "text": OCR_PROMPT_EXTRACT}, image_part]}]
            response = call_groq_with_fallback(messages, VISION_MODELS, MAX_TOKENS_OCR, is_json=True)
            result = json.loads(response.choices[0].message.content)

            if i == 0 or (roll_no == "NOT_FOUND" and result.get("roll_no")!= "NOT_FOUND"):
                roll_no = result.get("roll_no", "NOT_FOUND")
            if i == 0 or (name == "NOT_FOUND" and result.get("name")!= "NOT_FOUND"):
                name = result.get("name", "NOT_FOUND")

            page_text = result.get("transcription", "")
            all_transcriptions.append(f"\n--- Page {i+1} ---\n{page_text}")

            gc.collect()

            if i < total_pages - 1:
                print(f"=== Cooldown {PAGE_COOLDOWN}s before next page ===")
                time.sleep(PAGE_COOLDOWN)

    transcription = "\n".join(all_transcriptions)
    print(f"=== Total Transcription Length: {len(transcription)} chars ===")
    return roll_no, name, transcription

@app.route('/')
def serve_index():
    return send_from_directory('public', 'index.html')

@app.route('/extract-text', methods=['POST'])
def extract_text_only():
    print("\n=== /extract-text HIT ===")
    script_file = request.files.get('script')
    if not script_file: return jsonify({"error": "File required"}), 400
    script_path = os.path.join(UPLOAD_FOLDER, secure_filename(script_file.filename))
    script_file.save(script_path)
    try:
        roll_no, name, transcription = extract_info_from_pdf(script_path)
        print(f"=== OCR Total length: {len(transcription)} ===")
        if not transcription or len(transcription) < 20:
            return jsonify({"error": "OCR failed. Image too blurry or empty."}), 400
        return jsonify({"roll_no": roll_no, "name": name, "transcription": transcription})
    except Exception as e:
        print(f"=== ERROR: {str(e)} ===")
        if 'rate_limit_exceeded' in str(e) or 'All keys and models failed' in str(e):
            return jsonify({"error": "All API keys exhausted. Please wait 5-10 minutes or add more keys."}), 429
        return jsonify({"error": str(e)}), 500
    finally:
        if os.path.exists(script_path): os.remove(script_path)

@app.route('/evaluate', methods=['POST'])
def evaluate():
    print("\n=== /evaluate HIT ===")
    script_file = request.files.get('scripts')
    model_pdf = request.files.get('modelPdf')
    model_answer = request.form.get('modelAnswer', '')
    max_marks = int(request.form.get('maxMarks', '10'))
    if not script_file: return jsonify({"error": "Student script required"}), 400
    script_path = os.path.join(UPLOAD_FOLDER, secure_filename(script_file.filename))
    script_file.save(script_path)
    model_path = None
    try:
        final_model_answer = model_answer
        if model_pdf:
            model_path = os.path.join(UPLOAD_FOLDER, secure_filename(model_pdf.filename))
            model_pdf.save(model_path)
            with fitz.open(model_path) as doc:
                final_model_answer = "".join(page.get_text() for page in doc)
        if not final_model_answer.strip():
            return jsonify({"error": "Model answer empty"}), 400

        roll_no, name, transcription = extract_info_from_pdf(script_path)
        if not transcription.strip():
            return jsonify({"error": "No text extracted"}), 400

        print(f"=== OCR Success, Roll: {roll_no}, Name: {name}, Length: {len(transcription)} ===")
        result = calculate_dynamic_score(final_model_answer, transcription, max_marks)

        return jsonify({**result, "roll_no": roll_no, "name": name, "transcription": transcription})
    except Exception as e:
        import traceback
        traceback.print_exc()
        if 'rate_limit_exceeded' in str(e) or 'All keys and models failed' in str(e):
            return jsonify({"error": "All API keys exhausted. Please wait 5-10 minutes or add more keys."}), 429
        return jsonify({"error": f"Error: {str(e)}"}), 500
    finally:
        for p in [script_path, model_path]:
            if p and os.path.exists(p): os.remove(p)

@app.route('/evaluate-bulk', methods=['POST'])
def evaluate_bulk():
    print("\n=== /evaluate-bulk HIT ===")
    script_files = request.files.getlist('scripts')
    model_pdf = request.files.get('modelPdf')
    model_answer = request.form.get('modelAnswer', '')
    max_marks = int(request.form.get('maxMarks', '10'))

    if not script_files: return jsonify({"error": "Student scripts required"}), 400
    if len(script_files) > 10: return jsonify({"error": "Maximum 10 files allowed in bulk mode"}), 400

    model_path = None
    results = []

    try:
        final_model_answer = model_answer
        if model_pdf:
            model_path = os.path.join(UPLOAD_FOLDER, secure_filename(model_pdf.filename))
            model_pdf.save(model_path)
            with fitz.open(model_path) as doc:
                final_model_answer = "".join(page.get_text() for page in doc)
        if not final_model_answer.strip():
            return jsonify({"error": "Model answer empty"}), 400

        for idx, script_file in enumerate(script_files):
            print(f"\n=== Processing Student {idx+1}/{len(script_files)}: {script_file.filename} ===")

            script_path = os.path.join(UPLOAD_FOLDER, secure_filename(script_file.filename))
            script_file.save(script_path)

            try:
                roll_no, name, transcription = extract_info_from_pdf(script_path)
                if not transcription.strip():
                    results.append({
                        "filename": script_file.filename,
                        "roll_no": roll_no,
                        "name": name,
                        "marks_obtained": 0,
                        "max_marks": max_marks,
                        "feedback": "OCR Failed - No text extracted",
                        "error": "No text"
                    })
                    continue

                result = calculate_dynamic_score(final_model_answer, transcription, max_marks)

                results.append({
                    "filename": script_file.filename,
                    "roll_no": roll_no,
                    "name": name,
                    "marks_obtained": result['marks_obtained'],
                    "max_marks": max_marks,
                    "feedback": result['question_wise'][0]['feedback'] if result['question_wise'] else "No feedback",
                    "transcription": transcription[:200] + "..."
                })

            except Exception as e:
                print(f"=== Error processing {script_file.filename}: {str(e)} ===")
                error_msg = str(e)
                if 'rate_limit_exceeded' in error_msg or 'All keys and models failed' in error_msg:
                    error_msg = "All API keys exhausted. Skipping remaining files."
                    results.append({
                        "filename": script_file.filename,
                        "roll_no": "ALL_KEYS_EXHAUSTED",
                        "name": "ALL_KEYS_EXHAUSTED",
                        "marks_obtained": 0,
                        "max_marks": max_marks,
                        "feedback": error_msg,
                        "error": "rate_limit"
                    })
                    break
                else:
                    results.append({
                        "filename": script_file.filename,
                        "roll_no": "ERROR",
                        "name": "ERROR",
                        "marks_obtained": 0,
                        "max_marks": max_marks,
                        "feedback": f"Error: {error_msg[:100]}",
                        "error": error_msg
                    })
            finally:
                if os.path.exists(script_path): os.remove(script_path)
                if idx < len(script_files) - 1:
                    print(f"=== Reset: Cooling down {BATCH_COOLDOWN}s before next file ===")
                    gc.collect()
                    time.sleep(BATCH_COOLDOWN)

        return jsonify({"results": results, "total_students": len(results)})

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"Error: {str(e)}"}), 500
    finally:
        if model_path and os.path.exists(model_path): os.remove(model_path)

@app.route('/download-excel', methods=['POST'])
def download_excel():
    data = request.json
    results = data.get('results', [])
    file_name = data.get('file_name', 'evaluation_results').strip()
    subject_name = data.get('subject_name', 'General').strip()

    df_data = []
    for r in results:
        df_data.append({
            "File Name": r.get('filename', ''),
            "Roll No": r.get('roll_no', 'NOT_FOUND'),
            "Name": r.get('name', 'NOT_FOUND'),
            "Marks Obtained": r.get('marks_obtained', 0),
            "Max Marks": r.get('max_marks', 0),
            "Percentage": round((r.get('marks_obtained', 0) / r.get('max_marks', 1)) * 100, 2),
            "Feedback": r.get('feedback', '')
        })

    df = pd.DataFrame(df_data)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Evaluation Results')
    output.seek(0)

    safe_subject = re.sub(r'[^\w\s-]', '', subject_name).strip().replace(' ', '_')
    safe_filename = re.sub(r'[^\w\s-]', '', file_name).strip().replace(' ', '_')
    final_filename = f"{safe_filename}_{safe_subject}.xlsx"

    return send_file(
        output,
        as_attachment=True,
        download_name=final_filename,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )

@app.route('/download-pdf', methods=['POST'])
def download_pdf():
    data = request.json
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    styles = getSampleStyleSheet()
    elements = [Paragraph("ScriptSense AI - Evaluation Report", styles['Title']), Spacer(1, 12)]
    elements.append(Paragraph(f"<b>Roll No:</b> {data.get('roll_no', 'N/A')}", styles['Normal']))
    elements.append(Paragraph(f"<b>Name:</b> {data.get('name', 'N/A')}", styles['Normal']))
    elements.append(Paragraph(f"<b>Score:</b> {data.get('marks_obtained')} / {data.get('max_marks')}", styles['Heading2']))
    elements.append(Paragraph("<b>AI Transcription:</b>", styles['Heading3']))
    elements.append(Paragraph(data.get('transcription',''), styles['Normal']))
    elements.append(Paragraph("<b>Feedback:</b>", styles['Heading3']))
    elements.append(Paragraph(data.get('feedback',''), styles['Normal']))
    doc.build(elements)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True, download_name="report.pdf", mimetype='application/pdf')

if __name__ == '__main__':
    app.run(debug=True, port=5000, host='0.0.0.0')