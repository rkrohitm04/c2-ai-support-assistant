import { useState } from "react";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import CircularProgress from "@mui/material/CircularProgress";
import Divider from "@mui/material/Divider";
import Drawer from "@mui/material/Drawer";
import FormControl from "@mui/material/FormControl";
import IconButton from "@mui/material/IconButton";
import InputLabel from "@mui/material/InputLabel";
import MenuItem from "@mui/material/MenuItem";
import Select from "@mui/material/Select";
import Stack from "@mui/material/Stack";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import AddIcon from "@mui/icons-material/Add";
import CloseIcon from "@mui/icons-material/Close";
import DeleteOutlineIcon from "@mui/icons-material/DeleteOutline";
import SendIcon from "@mui/icons-material/Send";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  deleteAssistantSession,
  getAssistantSession,
  listAssistantSessions,
  sendAssistantMessage,
} from "../../api/assistant";
import { DEFAULT_USER_ID } from "../../api/client";
import { getErrorMessage } from "../../api/errors";
import { useUsers } from "../../hooks/useUsers";
import { AssistantMessageBubble, type ChatMessageItem } from "./AssistantMessageBubble";

interface AssistantDrawerProps {
  open: boolean;
  onClose: () => void;
}

const MUTATING_TOOLS = new Set([
  "create_ticket",
  "add_ticket_comment",
  "update_ticket_status",
]);

export function AssistantDrawer({ open, onClose }: AssistantDrawerProps) {
  const queryClient = useQueryClient();
  const { data: users = [] } = useUsers();

  const [actingUserId, setActingUserId] = useState<number>(DEFAULT_USER_ID);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessageItem[]>([]);
  const [input, setInput] = useState("");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const sessionsQuery = useQuery({
    queryKey: ["assistant-sessions", actingUserId],
    queryFn: () => listAssistantSessions(actingUserId),
    enabled: open,
  });

  const handleUserChange = (nextUserId: number) => {
    setActingUserId(nextUserId);
    setSessionId(null);
    setMessages([]);
    setErrorMessage(null);
  };

  const loadSession = async (targetId: string) => {
    setErrorMessage(null);
    try {
      const detail = await getAssistantSession(targetId, actingUserId);
      setSessionId(detail.id);
      setMessages(
        detail.messages.map((m) => ({
          id: String(m.id),
          role: m.role === "user" ? "user" : "assistant",
          content: m.content,
        })),
      );
    } catch (err: unknown) {
      setErrorMessage(getErrorMessage(err));
    }
  };

  const chatMutation = useMutation({
    mutationFn: (text: string) =>
      sendAssistantMessage({ message: text, session_id: sessionId }, actingUserId),
    onSuccess: (res) => {
      setSessionId(res.session_id);
      setMessages((prev) => [
        ...prev,
        {
          id: `asst-${Date.now()}`,
          role: "assistant",
          content: res.reply,
          sources: res.sources,
          toolsUsed: res.tools_used,
          requiresConfirmation: res.requires_confirmation,
          degraded: res.degraded,
        },
      ]);
      void queryClient.invalidateQueries({
        queryKey: ["assistant-sessions", actingUserId],
      });
      if (res.tools_used.some((t) => MUTATING_TOOLS.has(t))) {
        void queryClient.invalidateQueries({ queryKey: ["tickets"] });
        void queryClient.invalidateQueries({ queryKey: ["ticket"] });
      }
    },
    onError: (err: unknown) => {
      setErrorMessage(getErrorMessage(err));
    },
  });

  const handleSend = (overrideText?: string) => {
    const trimmed = (overrideText ?? input).trim();
    if (!trimmed || chatMutation.isPending) return;
    setErrorMessage(null);
    setMessages((prev) => [
      ...prev,
      { id: `user-${Date.now()}`, role: "user", content: trimmed },
    ]);
    if (overrideText === undefined) {
      setInput("");
    }
    chatMutation.mutate(trimmed);
  };

  const handleDeleteSession = async () => {
    if (!sessionId) return;
    try {
      await deleteAssistantSession(sessionId, actingUserId);
      setSessionId(null);
      setMessages([]);
      void queryClient.invalidateQueries({
        queryKey: ["assistant-sessions", actingUserId],
      });
    } catch (err: unknown) {
      setErrorMessage(getErrorMessage(err));
    }
  };

  const lastMessage = messages[messages.length - 1];
  const showConfirmButtons = Boolean(
    lastMessage?.role === "assistant" &&
    lastMessage.requiresConfirmation &&
    !chatMutation.isPending,
  );

  return (
    <Drawer
      anchor="right"
      open={open}
      onClose={onClose}
      PaperProps={{
        sx: {
          width: { xs: "100%", sm: 440 },
          display: "flex",
          flexDirection: "column",
        },
      }}
    >
      <Box
        sx={{
          p: 2,
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          borderBottom: 1,
          borderColor: "divider",
        }}
      >
        <Typography variant="h6">AI Support Assistant</Typography>
        <IconButton aria-label="Close assistant" onClick={onClose} size="small">
          <CloseIcon />
        </IconButton>
      </Box>

      <Stack spacing={1.5} sx={{ p: 2, borderBottom: 1, borderColor: "divider" }}>
        <FormControl size="small" fullWidth>
          <InputLabel id="assistant-user-label">Acting as (X-User-Id)</InputLabel>
          <Select
            labelId="assistant-user-label"
            label="Acting as (X-User-Id)"
            value={actingUserId}
            onChange={(e) => handleUserChange(Number(e.target.value))}
          >
            {users.length > 0 ? (
              users.map((u) => (
                <MenuItem key={u.id} value={u.id}>
                  {u.name} ({u.role})
                </MenuItem>
              ))
            ) : (
              <MenuItem value={DEFAULT_USER_ID}>User #{DEFAULT_USER_ID}</MenuItem>
            )}
          </Select>
        </FormControl>

        <Stack direction="row" spacing={1} alignItems="center">
          <FormControl size="small" fullWidth>
            <InputLabel id="assistant-session-label">Session</InputLabel>
            <Select
              labelId="assistant-session-label"
              label="Session"
              value={sessionId ?? ""}
              onChange={(e) => {
                const val = String(e.target.value);
                if (val) void loadSession(val);
              }}
            >
              <MenuItem value="">
                <em>New conversation</em>
              </MenuItem>
              {(sessionsQuery.data ?? []).map((s) => (
                <MenuItem key={s.id} value={s.id}>
                  {s.title}
                </MenuItem>
              ))}
            </Select>
          </FormControl>

          <IconButton
            aria-label="New chat"
            onClick={() => {
              setSessionId(null);
              setMessages([]);
              setErrorMessage(null);
            }}
          >
            <AddIcon />
          </IconButton>
          <IconButton
            aria-label="Delete session"
            disabled={!sessionId}
            onClick={() => void handleDeleteSession()}
          >
            <DeleteOutlineIcon />
          </IconButton>
        </Stack>
      </Stack>

      <Box sx={{ flexGrow: 1, overflowY: "auto", p: 2 }}>
        {errorMessage ? (
          <Alert severity="error" sx={{ mb: 2 }}>
            {errorMessage}
          </Alert>
        ) : null}

        {messages.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            Ask about support policies and SLAs, check live ticket statuses (e.g.,
            &ldquo;What is the status of ticket #1?&rdquo;), or create and update
            tickets with confirmation.
          </Typography>
        ) : null}

        <Stack spacing={1.5}>
          {messages.map((msg) => (
            <AssistantMessageBubble key={msg.id} message={msg} />
          ))}

          {chatMutation.isPending ? (
            <Stack direction="row" spacing={1} alignItems="center">
              <CircularProgress size={16} />
              <Typography variant="caption" color="text.secondary">
                Thinking…
              </Typography>
            </Stack>
          ) : null}

          {showConfirmButtons ? (
            <Stack direction="row" spacing={1}>
              <Button
                size="small"
                variant="contained"
                onClick={() => handleSend("confirm")}
              >
                Confirm
              </Button>
              <Button
                size="small"
                variant="outlined"
                color="inherit"
                onClick={() => handleSend("cancel")}
              >
                Cancel
              </Button>
            </Stack>
          ) : null}
        </Stack>
      </Box>

      <Divider />
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          handleSend();
        }}
        sx={{ p: 1.5, display: "flex", gap: 1 }}
      >
        <TextField
          size="small"
          fullWidth
          placeholder="Ask about policies or your tickets…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={chatMutation.isPending}
        />
        <IconButton
          type="submit"
          color="primary"
          aria-label="Send message"
          disabled={!input.trim() || chatMutation.isPending}
        >
          <SendIcon />
        </IconButton>
      </Box>
    </Drawer>
  );
}
