# SOP-Guided Claims Support Agent

An intelligent, policy-governed insurance claims assistant that follows a strict Standard Operating Procedure (SOP) while maintaining natural human conversation. 

The LLM phrases the conversation, while deterministic Python code manages identity verification, workflow phases, tool execution, and grounded data access.

---

## 🎥 Walkthrough & Interface

![SOP Agent Walkthrough](docs/images/sop_agent_walkthrough.gif)

### 📸 Application Views

| Initial Claims Desk View | Active Case Conversation & Live Inspector | Pre-configured Scenario & Demos |
| :---: | :---: | :---: |
| ![Initial View](docs/images/sop_agent_initial.png) | ![Chat View](docs/images/sop_agent_chat.png) | ![Demo Scenarios](docs/images/sop_agent_demo.png) |

---

## ⚡ Quickstart (Run Locally)

You can run this project locally without any complex setup.

### 1. Prerequisites
- Python 3.11+ installed

### 2. Install Dependencies
```bash
pip install -r requirements.txt
```

### 3. Run the Server
From the root of this project, start the local server:

```powershell
python -m uvicorn server.main:app --host 127.0.0.1 --port 8000
```
*(Or run `python run_server.py`)*

### 4. Open in Browser
Open **[http://localhost:8000](http://localhost:8000)** in your browser.

> [!TIP]
> You can paste your API key (Gemini, Anthropic, or OpenAI) directly in the UI header input, or test pre-configured scenarios using the built-in demo panel on the right!

---

## 🧭 Key Features

- **🛡️ Strict Identity Verification Gate**: Requires matching 3 of 5 identity fields before any claim details are unlocked.
- **📊 Real-time SOP Phase Tracker**: Visually tracks call progress through 4 distinct phases:
  - `VERIFY_ID` (*Strict*)
  - `RESOLVE_INTENT` (*Guided*)
  - `PROCESS_CASE` (*Grounded*)
  - `POST_PROCESS` (*Strict*)
- **🔍 Live State & Guardrails Inspector**: Shows identity matching, latency metrics, active tools, turn counts, and safety fallbacks in real-time.
- **🧪 Interactive Scenario Suite**: One-click demo buttons to simulate diverse caller behaviors (e.g., frustrated callers, spoken digits, refusal of SSN, denial explanations).
- **🔒 Grounded Responses**: The agent only answers based on verified claim records and cannot hallucinate or disclose unverified PII.

---

## 🏗️ Architecture Workflow

```mermaid
flowchart LR
  user[Caller Message] --> extract[Extract Typed JSON]
  extract --> merge[Merge into State]
  merge --> policy[Policy Decision]
  policy --> plan[Response Plan]
  plan --> respond[LLM Phrasing]
  respond --> guard[Output Guard]
  guard --> trace[Live Inspector & Output]
```

---

## 📄 License & Attribution
Forked and customized for local development and interactive claims assistance evaluation.
