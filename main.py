import re
import sqlite3
import uuid
from typing import Optional, List, Dict, Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import requests

app = FastAPI(title="M&P Studio AI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL = "llama3.2:3b"
DB_PATH = "mp_studio.db"

USERS = {
    "pharma_lead": {
        "password": "pharma123",
        "role": "pharma",
        "name": "Hassan Ali",
        "departments": ["pharma_sales", "pharma_field", "logistics"],
    },
    "telecom_lead": {
        "password": "telecom123",
        "role": "telecom",
        "name": "Waqas Ahmed",
        "departments": ["telecom_sales", "telecom_support", "logistics"],
    },
    "admin": {
        "password": "admin123",
        "role": "admin",
        "name": "Syed Zain Ali Zaidi",
        "departments": [
            "pharma_sales",
            "pharma_field",
            "telecom_sales",
            "telecom_support",
            "logistics",
        ],
    },
}

SESSIONS: Dict[str, Dict[str, Any]] = {}
CHAT_HISTORY: Dict[str, List[Dict[str, str]]] = {}


class LoginRequest(BaseModel):
    username: str
    password: str


class ChatRequest(BaseModel):
    message: str
    attached_text: Optional[str] = None


def get_session(token: str):
    if not token or token not in SESSIONS:
        raise HTTPException(
            status_code=401, detail="Not logged in or invalid token"
        )
    return SESSIONS[token]


KNOWLEDGE_BASE = [
    {
        "topic": "warranty",
        "keywords": ["warranty", "repair", "samsung", "device"],
        "content": (
            "M&P handles Samsung device warranty fulfillment. Devices sent"
            " for repair are logged, tracked through the courier network, and"
            " returned to the customer within 7 to 10 business days."
        ),
    },
    {
        "topic": "dcrs",
        "keywords": ["dcrs", "field visit", "check-in", "location verification"],
        "content": (
            "DCRS is used by pharma field representatives to log pharmacy and"
            " doctor visits, verifying attendance via location based check in."
        ),
    },
    {
        "topic": "returns",
        "keywords": ["return", "refund", "exchange"],
        "content": (
            "Products ordered through AppTak cannot be returned or exchanged"
            " once the order is confirmed, in line with standard pharmaceutical"
            " distribution practice."
        ),
    },
]


def search_knowledge_base(query: str):
    query_lower = query.lower()
    best_match = None
    best_score = 0
    for doc in KNOWLEDGE_BASE:
        score = sum(1 for kw in doc["keywords"] if kw in query_lower)
        if score > best_score:
            best_score = score
            best_match = doc
    return best_match


def run_query(sql: str, params=()):
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()]
        conn.close()
        return rows
    except Exception as e:
        print(f"Database error: {e}")
        return []


def query_order(message: str):
    match = re.search(r"apt-\d+", message.lower())
    if match:
        return run_query(
            "SELECT * FROM orders WHERE LOWER(order_number) = ?",
            (match.group(0).lower(),),
        )
    return run_query("SELECT * FROM orders ORDER BY created_at DESC LIMIT 5")


def query_shipment(message: str):
    match = re.search(r"trk-\d+", message.lower())
    if match:
        return run_query(
            "SELECT * FROM shipments WHERE LOWER(tracking_id) = ?",
            (match.group(0).lower(),),
        )
    return run_query(
        "SELECT * FROM shipments ORDER BY last_updated DESC LIMIT 5"
    )


def query_sales(message: str):
    return run_query(
        "SELECT rep_name, department, SUM(units_sold) as total_units,"
        " SUM(revenue) as total_revenue FROM sales_activity WHERE department ="
        " 'pharma_sales' GROUP BY rep_name ORDER BY total_revenue DESC"
    )


def query_telecom_sales(message: str):
    return run_query(
        "SELECT rep_name, department, SUM(units_sold) as total_units,"
        " SUM(revenue) as total_revenue FROM sales_activity WHERE department ="
        " 'telecom_sales' GROUP BY rep_name ORDER BY total_revenue DESC"
    )


def query_visits(message: str):
    return run_query(
        "SELECT * FROM field_visits ORDER BY visit_date DESC LIMIT 5"
    )


def query_support(message: str):
    match = re.search(r"sup-\d+", message.lower())
    if match:
        return run_query(
            "SELECT * FROM support_tickets WHERE LOWER(ticket_number) = ?",
            (match.group(0).lower(),),
        )
    return run_query(
        "SELECT * FROM support_tickets ORDER BY created_at DESC LIMIT 5"
    )


def query_warehouse(message: str):
    msg_words = [
        w for w in re.findall(r"\w+", message.lower())
        if len(w) > 3 and w not in ["stock", "inventory", "warehouse", "check", "avail", "show", "what", "which", "performance"]
    ]
    if msg_words:
        for word in msg_words:
            res = run_query(
                "SELECT product_name, warehouse_location, quantity_available FROM warehouse_stock WHERE LOWER(product_name) LIKE ? ORDER BY quantity_available DESC",
                (f"%{word}%",)
            )
            if res:
                return res
    return run_query(
        "SELECT product_name, warehouse_location, quantity_available FROM warehouse_stock ORDER BY quantity_available ASC LIMIT 8"
    )


ROUTES = {
    "order_lookup": (query_order, "structured_query (orders)"),
    "shipment_lookup": (query_shipment, "structured_query (shipments)"),
    "sales_lookup": (query_sales, "structured_query (pharma sales)"),
    "telecom_sales_lookup": (
        query_telecom_sales,
        "structured_query (telecom sales)",
    ),
    "visit_lookup": (query_visits, "structured_query (field visits)"),
    "support_lookup": (query_support, "structured_query (support tickets)"),
    "warehouse_lookup": (
        query_warehouse,
        "structured_query (warehouse stock)",
    ),
}


def classify_intent(message: str):
    msg = message.lower()

    if any(p in msg for p in ["earlier", "previous chat", "last discussion", "what did i ask", "search chat", "search history", "we discussed", "we talked"]):
        return "chat_history_search", None

    if msg.strip() in ["hi", "hello", "hey", "greetings", "good morning", "good afternoon", "aoa", "assalam o alaikum"]:
        return "general_greeting", None

    if (
        re.search(r"sup-\d+", msg)
        or "ticket" in msg
        or ("repair" in msg and "samsung" in msg)
    ):
        return "support_lookup", "telecom_support"
    
    if "stock" in msg or "inventory" in msg or "warehouse" in msg or "product" in msg or "available" in msg:
        return "warehouse_lookup", "logistics"
        
    if re.search(r"apt-\d+", msg) or "order" in msg:
        return "order_lookup", "pharma_sales"
        
    if (
        re.search(r"trk-\d+", msg)
        or "shipment" in msg
        or "tracking" in msg
        or "delivery" in msg
    ):
        return "shipment_lookup", "logistics"
        
    if "telecom" in msg and ("sales" in msg or "revenue" in msg or "performance" in msg):
        return "telecom_sales_lookup", "telecom_sales"
        
    if "sales" in msg or "revenue" in msg or "units sold" in msg:
        return "sales_lookup", "pharma_sales"
        
    if (
        "visit" in msg
        or "field rep" in msg
        or ("pharmacy" in msg and "warranty" not in msg)
    ):
        return "visit_lookup", "pharma_field"

    kb_match = search_knowledge_base(message)
    if kb_match:
        return "knowledge_base", None

    return "general_chat", None


def search_past_chat(token: str, query: str) -> List[Dict[str, str]]:
    history = CHAT_HISTORY.get(token, [])
    if not history:
        return []
    
    ignore_words = {"what", "did", "ask", "earlier", "previous", "chat", "history", "search", "about", "show", "me", "the"}
    keywords = [w.lower() for w in re.findall(r"\w+", query) if w.lower() not in ignore_words]
    
    if not keywords:
        return history[-5:]
        
    matched = []
    for turn in history:
        combined = f"{turn.get('q', '')} {turn.get('a', '')}".lower()
        if any(kw in combined for kw in keywords):
            matched.append(turn)
            
    return matched if matched else history[-3:]


def ask_ollama(prompt: str) -> Optional[str]:
    try:
        response = requests.post(
            OLLAMA_URL,
            json={
                "model": MODEL, 
                "prompt": prompt, 
                "stream": False,
                "options": {"temperature": 0.7, "top_p": 0.9}
            },
            timeout=60,
        )
        response.raise_for_status()
        res = response.json().get("response", "").strip()
        return res if res else None
    except Exception as e:
        print(f"Ollama connection error: {e}")
        return None


@app.post("/login")
def login(req: LoginRequest):
    user = USERS.get(req.username)
    if not user or user["password"] != req.password:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    
    token = str(uuid.uuid4())
    SESSIONS[token] = user
    if token not in CHAT_HISTORY:
        CHAT_HISTORY[token] = []
    
    return {
        "token": token,
        "name": user["name"],
        "role": user["role"]
    }


@app.post("/logout")
def logout(x_auth_token: Optional[str] = Header(None)):
    if x_auth_token in SESSIONS:
        del SESSIONS[x_auth_token]
    if x_auth_token in CHAT_HISTORY:
        del CHAT_HISTORY[x_auth_token]
    return {"status": "logged out"}


@app.get("/search-history")
def search_history_endpoint(q: str = Query(""), x_auth_token: Optional[str] = Header(None)):
    get_session(x_auth_token)
    results = search_past_chat(x_auth_token, q)
    return {"results": results, "count": len(results)}


@app.get("/dashboard")
def get_dashboard(
    department: str = Query("all"),
    days: int = Query(30),
    x_auth_token: Optional[str] = Header(None)
):
    session = get_session(x_auth_token)
    user_depts = session["departments"]

    filter_depts = user_depts if department == "all" else [department]
    filter_depts = [d for d in filter_depts if d in user_depts]

    placeholders = ",".join("?" for _ in filter_depts)

    orders_sql = f"SELECT status, COUNT(*) as count FROM orders WHERE department IN ({placeholders}) GROUP BY status" if filter_depts else ""
    tickets_sql = f"SELECT status, COUNT(*) as count FROM support_tickets WHERE department IN ({placeholders}) GROUP BY status" if filter_depts else ""
    
    pharma_sales_sql = "SELECT rep_name, SUM(revenue) as revenue FROM sales_activity WHERE department = 'pharma_sales' GROUP BY rep_name"
    telecom_sales_sql = "SELECT rep_name, SUM(revenue) as revenue FROM sales_activity WHERE department = 'telecom_sales' GROUP BY rep_name"
    
    low_stock_sql = "SELECT product_name, warehouse_location, quantity_available FROM warehouse_stock WHERE quantity_available < 50 ORDER BY quantity_available ASC LIMIT 5"

    order_status = run_query(orders_sql, tuple(filter_depts)) if orders_sql else []
    support_status = run_query(tickets_sql, tuple(filter_depts)) if filter_depts else []
    
    pharma_sales = run_query(pharma_sales_sql) if "pharma_sales" in filter_depts else []
    telecom_sales = run_query(telecom_sales_sql) if "telecom_sales" in filter_depts else []
    low_stock = run_query(low_stock_sql) if "logistics" in filter_depts else []

    total_orders = sum(r["count"] for r in order_status)
    total_tickets = sum(r["count"] for r in support_status)
    
    visits_res = run_query("SELECT COUNT(*) as cnt FROM field_visits") if "pharma_field" in filter_depts else [{"cnt": 0}]
    total_visits = visits_res[0]["cnt"] if visits_res else 0

    rev_pharma = sum(r["revenue"] for r in pharma_sales)
    rev_telecom = sum(r["revenue"] for r in telecom_sales)
    total_revenue = rev_pharma + rev_telecom

    return {
        "allowed_departments": user_depts,
        "totals": {
            "total_orders": total_orders,
            "total_tickets": total_tickets,
            "total_visits": total_visits,
            "total_revenue": total_revenue
        },
        "order_status": order_status,
        "support_status": support_status,
        "pharma_sales": pharma_sales,
        "telecom_sales": telecom_sales,
        "low_stock": low_stock
    }


@app.post("/chat")
def chat(req: ChatRequest, x_auth_token: Optional[str] = Header(None)):
    session = get_session(x_auth_token)
    user_depts = session["departments"]
    
    intent, required_dept = classify_intent(req.message)

    if required_dept and required_dept not in user_depts:
        answer = f"Access Denied: You do not have permission to access data for {required_dept.replace('_', ' ')}."
        return {"answer": answer, "response": answer, "message": answer, "routing": "access_denied", "source": "access_control"}

    if intent == "chat_history_search":
        past_turns = search_past_chat(x_auth_token, req.message)
        if not past_turns:
            answer = "No relevant previous chat history found for your query."
        else:
            formatted_history = "\n\n".join([f"• Q: {t['q']}\n  A: {t['a']}" for t in past_turns])
            answer = f"Here is what I found in our past conversations:\n\n{formatted_history}"
        return {"answer": answer, "response": answer, "message": answer, "routing": "chat_history", "source": "chat_history"}

    if intent == "general_greeting":
        answer = f"Hello {session['name']}! How can I assist you with orders, stock, support, or sales today?"
        return {"answer": answer, "response": answer, "message": answer, "routing": "general_chat", "source": "local_bot"}

    if intent in ROUTES:
        func, route_label = ROUTES[intent]
        db_results = func(req.message)
        
        prompt = (
            f"User asked: '{req.message}'. Database results: {db_results}. "
            f"Attached context: {req.attached_text or 'None'}. "
            f"Provide a clear, direct, and concise summary. Use Pakistani Rupees (PKR) for revenue or monetary figures."
        )
        answer = ask_ollama(prompt)
        if not answer or not answer.strip():
            answer = f"Database query executed successfully. Details: {db_results}"

        CHAT_HISTORY[x_auth_token].append({"q": req.message, "a": answer})
        return {"answer": answer, "response": answer, "message": answer, "routing": route_label, "source": "database_query"}

    kb_match = search_knowledge_base(req.message)
    if kb_match:
        prompt = f"User asked: '{req.message}'. Knowledge base context: {kb_match['content']}. Answer directly."
        answer = ask_ollama(prompt)
        if not answer or not answer.strip():
            answer = kb_match["content"]

        CHAT_HISTORY[x_auth_token].append({"q": req.message, "a": answer})
        return {"answer": answer, "response": answer, "message": answer, "routing": kb_match["topic"], "source": "knowledge_base"}

    prompt = f"User asked: '{req.message}'. Attached file context: {req.attached_text or 'None'}. Answer concisely."
    answer = ask_ollama(prompt)
    if not answer or not answer.strip():
        answer = "I'm here to assist with M&P operational data, orders, shipments, and support."

    CHAT_HISTORY[x_auth_token].append({"q": req.message, "a": answer})
    return {"answer": answer, "response": answer, "message": answer, "routing": "general_chat", "source": "ollama_llm"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
