// 채팅 화면에서 사용할 HTML 요소를 가져옵니다.
const form = document.getElementById("chat-form");
const questionInput = document.getElementById("question");
const sendButton = document.getElementById("send-button");
const conversation = document.getElementById("conversation");
const messages = document.getElementById("messages");
const welcome = document.getElementById("welcome");
const status = document.getElementById("status");
// 질문 처리 중 중복 제출을 방지하기 위한 상태입니다.
let isSending = false;

// 입력값에 따라 입력창과 전송 버튼 상태를 갱신합니다.
function updateInput() {
    questionInput.disabled = isSending;
    sendButton.disabled = isSending || !questionInput.value.trim();
    form.setAttribute("aria-busy", String(isSending));
    sendButton.firstChild.textContent = isSending ? "생성 중 " : "전송 ";
}

// 현재 요청 상태를 표시합니다.
function showStatus(text) {
    status.textContent = text;
}

// 새 메시지가 보이도록 대화 영역을 아래로 이동합니다.
function scrollToBottom() {
    conversation.scrollTop = conversation.scrollHeight;
}

// 사용자 또는 AI 메시지 영역을 생성합니다.
function addMessage(role, text) {
    const message = document.createElement("article");
    message.className = `message ${role}`;
    const label = document.createElement("div");
    label.className = "message-label";
    label.textContent = role === "user" ? "나" : "HEALTHMATE AI";
    const body = document.createElement("div");
    body.className = "message-body";
    // 모델이 출력한 문자열도 HTML로 실행하지 않습니다.
    body.textContent = text;
    message.append(label, body);
    messages.append(message);
    scrollToBottom();
    return body;
}

// 응답 처리 중 발생한 오류를 화면에 표시합니다.
function showMessageError(body, text) {
    if (!body.textContent) {
        body.classList.add("message-error");
        body.setAttribute("role", "alert");
        body.textContent = text;
    } else {
        const notice = document.createElement("p");
        notice.className = "message-error";
        notice.setAttribute("role", "alert");
        notice.textContent = text;
        body.parentElement.append(notice);
    }
    showStatus("");
    scrollToBottom();
}

// HTTP 상태 코드에 맞는 오류 안내 문구를 반환합니다.
function httpError(code) {
    const errors = {
        400: "조회 조건을 확인하고 다시 질문해 주세요.",
        401: "개인 건강 기록을 조회하려면 HEALTHMATE에 로그인해야 합니다.",
        403: "해당 정보에 접근할 권한이 없습니다.",
        422: "질문을 올바르게 입력하고 다시 전송해 주세요.",
        502: "AI 또는 외부 서비스에서 응답을 처리하지 못했습니다.",
        503: "AI 또는 HEALTHMATE 서버에 연결할 수 없습니다.",
        504: "응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요."
    };
    return errors[code] || "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.";
}

// SSE 이벤트를 읽어 AI 답변을 순서대로 표시합니다.
async function readSse(response, answerBody) {
    if (!response.body || !response.headers.get("content-type")?.includes("text/event-stream")) {
        throw new Error("스트리밍 응답을 받지 못했습니다.");
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let eventName = "";
    let dataLines = [];
    let completed = false;
    let streamError = null;

    function handleLine(line) {
        if (line === "") {
            if (dataLines.length === 0) {
                eventName = "";
                return;
            }
            let data;
            try {
                data = JSON.parse(dataLines.join("\n"));
            } catch {
                throw new Error("AI 응답 형식을 확인할 수 없습니다.");
            }
            if (eventName === "chunk" && !completed && !streamError) {
                if (typeof data.text !== "string") {
                    throw new Error("AI 응답 내용을 확인할 수 없습니다.");
                }
                answerBody.append(document.createTextNode(data.text));
                showStatus("AI 답변 생성 중…");
                scrollToBottom();
            } else if (eventName === "done" && data.completed === true) {
                completed = true;
            } else if (eventName === "error") {
                streamError = "답변 생성 중 오류가 발생했습니다. 다시 시도해 주세요.";
            }
            eventName = "";
            dataLines = [];
            return;
        }
        if (line.startsWith(":")) return;
        const separator = line.indexOf(":");
        const field = separator < 0 ? line : line.slice(0, separator);
        let value = separator < 0 ? "" : line.slice(separator + 1);
        if (value.startsWith(" ")) value = value.slice(1);
        if (field === "event") eventName = value;
        if (field === "data") dataLines.push(value);
    }

    function readLines(final = false) {
        // CRLF가 네트워크 조각 사이에서 끊겨도 한 줄로 처리합니다.
        let match = /\r\n|\r|\n/.exec(buffer);
        while (match) {
            if (!final && match[0] === "\r" && match.index === buffer.length - 1) break;
            const line = buffer.slice(0, match.index);
            buffer = buffer.slice(match.index + match[0].length);
            handleLine(line);
            match = /\r\n|\r|\n/.exec(buffer);
        }
    }

    try {
        // done 이후에도 EOF까지 읽어 서버의 정상 완료 기록 저장을 기다립니다.
        while (true) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            readLines();
        }
        buffer += decoder.decode();
        readLines(true);
        if (streamError) throw new Error(streamError);
        if (!completed) throw new Error("답변 연결이 중간에 종료되었습니다. 다시 시도해 주세요.");
    } catch (error) {
        await reader.cancel().catch(() => {});
        if (error instanceof TypeError) {
            throw new Error("답변 연결이 중간에 종료되었습니다. 다시 시도해 주세요.");
        }
        throw error;
    } finally {
        reader.releaseLock();
    }
}

// 질문을 서버에 보내고 답변이 끝날 때까지 상태를 관리합니다.
async function sendQuestion(event) {
    event.preventDefault();
    const question = questionInput.value.trim();
    if (isSending || !question) return;

    isSending = true;
    questionInput.value = "";
    updateInput();
    welcome.hidden = true;
    addMessage("user", question);
    const answerBody = addMessage("assistant", "");
    showStatus("AI 답변을 요청하는 중…");

    try {
        let response;
        try {
            response = await fetch("/chat/stream", {
                method: "POST",
                credentials: "same-origin",
                cache: "no-store",
                headers: { "Content-Type": "application/json", "Accept": "text/event-stream" },
                body: JSON.stringify({ question })
            });
        } catch {
            throw new Error("AI AGENT 서버에 연결할 수 없습니다. 서버 실행 상태를 확인해 주세요.");
        }
        if (!response.ok) throw new Error(httpError(response.status));
        await readSse(response, answerBody);
        showStatus("답변이 완료되었습니다.");
    } catch (error) {
        showMessageError(answerBody, error.message || "응답 처리 중 오류가 발생했습니다.");
    } finally {
        isSending = false;
        updateInput();
        questionInput.focus();
    }
}

// 전송 버튼과 질문 전송 함수를 연결합니다.
form.addEventListener("submit", sendQuestion);
questionInput.addEventListener("input", updateInput);
questionInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (!sendButton.disabled) form.requestSubmit();
    }
});
// 추천 질문 버튼의 클릭 동작을 연결합니다.
document.querySelectorAll(".suggestion").forEach((button) => {
    button.addEventListener("click", () => {
        if (isSending) return;
        questionInput.value = button.dataset.question;
        updateInput();
        questionInput.focus();
    });
});
updateInput();
