import Chip from "@mui/material/Chip";
import Paper from "@mui/material/Paper";
import Stack from "@mui/material/Stack";
import Typography from "@mui/material/Typography";

export interface ChatMessageItem {
  id: string;
  role: "user" | "assistant";
  content: string;
  sources?: string[];
  toolsUsed?: string[];
  requiresConfirmation?: boolean;
  degraded?: boolean;
}

interface AssistantMessageBubbleProps {
  message: ChatMessageItem;
}

export function AssistantMessageBubble({ message }: AssistantMessageBubbleProps) {
  const isUser = message.role === "user";
  const hasBadges =
    !isUser &&
    ((message.sources && message.sources.length > 0) ||
      (message.toolsUsed && message.toolsUsed.length > 0) ||
      Boolean(message.degraded));

  return (
    <Paper
      variant="outlined"
      sx={{
        p: 1.5,
        alignSelf: isUser ? "flex-end" : "flex-start",
        maxWidth: "92%",
        bgcolor: isUser ? "primary.main" : "background.paper",
        color: isUser ? "primary.contrastText" : "text.primary",
      }}
    >
      <Typography
        variant="body2"
        sx={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}
      >
        {message.content}
      </Typography>

      {hasBadges ? (
        <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap sx={{ mt: 1 }}>
          {message.sources?.map((src) => (
            <Chip key={src} label={`KB: ${src}`} size="small" variant="outlined" />
          ))}
          {message.toolsUsed?.map((tool, index) => (
            <Chip
              key={`${tool}-${index}`}
              label={`MCP: ${tool}`}
              size="small"
              color="info"
              variant="outlined"
            />
          ))}
          {message.degraded ? (
            <Chip label="Degraded mode" size="small" color="warning" />
          ) : null}
        </Stack>
      ) : null}
    </Paper>
  );
}
