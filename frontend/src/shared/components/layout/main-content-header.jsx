import { useEffect } from "react";
import PropTypes from "prop-types";
import { useNavigate } from "react-router-dom";
import { Bell, PanelLeft, PanelLeftClose } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import { useSidebar } from "@/shared/hooks/useSidebar";
import { useSystemNotificationsContext } from "@/shared/context/SystemNotificationsContext";

export default function MainContentHeader({
  title,
  subtitle,
  actions,
  customContent,
}) {
  const { toggle, isOpen } = useSidebar();
  const navigate = useNavigate();
  const { unreadCount } = useSystemNotificationsContext();
  useEffect(() => {
    const handleKeyDown = (event) => {
      if (
        (event.ctrlKey || event.metaKey) &&
        event.key === "b" &&
        !event.target.closest("input, textarea, [contenteditable=true]")
      ) {
        event.preventDefault();
        toggle();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [toggle]);
  return (
    <header className="workspace-header scrollbar-thin-theme z-20 border-b bg-card/95 backdrop-blur">
      <div className="workspace-header-main">
        <Button
          id="workspace-navigation-toggle"
          variant="ghost"
          size="icon"
          onClick={toggle}
          className="shrink-0"
          aria-expanded={isOpen}
          aria-label={isOpen ? "Close navigation" : "Open navigation"}
        >
          {isOpen ? (
            <PanelLeftClose className="h-5 w-5" />
          ) : (
            <PanelLeft className="h-5 w-5" />
          )}
        </Button>
        <div className="min-w-0 flex-1">
          {customContent || (
            <>
              <h1 className="truncate text-base font-semibold">{title}</h1>
              {subtitle && (
                <p className="hidden truncate text-xs text-muted-foreground md:block">
                  {subtitle}
                </p>
              )}
            </>
          )}
        </div>
      </div>
      <div className="workspace-header-actions">
        {actions}
        <Button
          variant="ghost"
          size="icon"
          onClick={() => navigate("/notifications")}
          className="relative shrink-0"
          aria-label={unreadCount > 0 ? `Notifications (${unreadCount} unread)` : "Notifications"}
          title="Notifications"
        >
          <Bell className="h-4 w-4" />
          {unreadCount > 0 && (
            <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-[16px] items-center justify-center rounded-full bg-loss px-1 text-[10px] font-semibold leading-none text-white">
              {unreadCount > 99 ? "99+" : unreadCount}
            </span>
          )}
        </Button>
      </div>
    </header>
  );
}
MainContentHeader.propTypes = {
  title: PropTypes.string,
  subtitle: PropTypes.string,
  actions: PropTypes.node,
  customContent: PropTypes.node,
};
