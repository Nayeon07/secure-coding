(() => {
  "use strict";

  const chat = document.getElementById("chat");
  if (!chat || typeof io !== "function") return;

  const socket = io();
  const parseDate = (timestamp) => {
    const date = new Date(timestamp);
    return Number.isNaN(date.getTime()) ? null : date;
  };

  const dateKey = (date) => [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0")
  ].join("-");

  const dateLabel = (date) => new Intl.DateTimeFormat("ko-KR", {
    year: "numeric", month: "long", day: "numeric", weekday: "short"
  }).format(date);

  const timeLabel = (date) => new Intl.DateTimeFormat("ko-KR", {
    hour: "numeric", minute: "2-digit", hour12: true
  }).format(date);

  const addDateSeparator = (list, date, beforeNode = null) => {
    const separator = document.createElement("li");
    separator.className = "chat-date-separator";
    separator.textContent = dateLabel(date);
    if (beforeNode) list.insertBefore(separator, beforeNode);
    else list.appendChild(separator);
  };

  const decorateStoredMessages = (list) => {
    let previousDateKey = null;
    list.querySelectorAll(".chat-message[data-timestamp]").forEach((item) => {
      if (item.dataset.timeDecorated === "true") return;
      const date = parseDate(item.dataset.timestamp);
      if (date) {
        const currentDateKey = dateKey(date);
        if (currentDateKey !== previousDateKey) addDateSeparator(list, date, item);
        item.textContent = `[${timeLabel(date)}] ${item.textContent}`;
        item.dataset.dateKey = currentDateKey;
        previousDateKey = currentDateKey;
      }
      item.dataset.timeDecorated = "true";
    });
  };

  const appendMessage = (list, username, message, timestamp) => {
    const item = document.createElement("li");
    item.className = "chat-message";
    const date = parseDate(timestamp);
    const priorMessages = list.querySelectorAll(".chat-message");
    const priorDateKey = priorMessages.length ? priorMessages[priorMessages.length - 1].dataset.dateKey : null;
    if (date && dateKey(date) !== priorDateKey) addDateSeparator(list, date);
    item.textContent = `${date ? `[${timeLabel(date)}] ` : ""}${username}: ${message}`;
    if (date) item.dataset.dateKey = dateKey(date);
    list.appendChild(item);
    list.scrollTop = list.scrollHeight;
  };

  const scrollToLatest = (list) => {
    list.scrollTop = list.scrollHeight;
  };

  if (chat.dataset.chatMode === "global") {
    const list = document.getElementById("messages");
    const input = document.getElementById("chat-input");
    const button = document.getElementById("chat-send");
    decorateStoredMessages(list);
    scrollToLatest(list);

    socket.on("message", (data) => appendMessage(list, data.username, data.message, data.created_at));
    const sendGlobalMessage = () => {
      const message = input.value.trim();
      if (message) socket.emit("send_message", {message});
      input.value = "";
    };
    button.addEventListener("click", sendGlobalMessage);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") sendGlobalMessage();
    });
    return;
  }

  if (chat.dataset.chatMode === "private") {
    const conversationId = chat.dataset.conversationId;
    const list = document.getElementById("private-messages");
    const input = document.getElementById("private-input");
    const button = document.getElementById("private-send");
    decorateStoredMessages(list);
    scrollToLatest(list);

    socket.on("connect", () => socket.emit("join_conversation", {conversation_id: conversationId}));
    socket.on("private_message", (data) => {
      if (data.conversation_id === conversationId) appendMessage(list, data.username, data.message, data.created_at);
    });
    const sendPrivateMessage = () => {
      const message = input.value.trim();
      if (message) socket.emit("send_private_message", {conversation_id: conversationId, message});
      input.value = "";
    };
    button.addEventListener("click", sendPrivateMessage);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") sendPrivateMessage();
    });
  }
})();
