import { BookOpen, UserRound, LogOut } from "lucide-react";
import { api } from "./api";
export function Brand() {
  return (
    <strong className="brand">
      <span>
        <BookOpen size={25} />
      </span>
      知问课堂
    </strong>
  );
}
export function Header({
  name,
  children,
  locked = false,
}: {
  name: string;
  children?: React.ReactNode;
  locked?: boolean;
}) {
  return (
    <header>
      <Brand />
      {children}
      <div className="user">
        <UserRound />
        {name}
        <button
          className="bare"
          disabled={locked}
          onClick={async () => {
            try {
              await api.logout();
              location.replace("/login");
            } catch {
              alert("退出失败，请重试");
            }
          }}
        >
          <LogOut />
          退出登录
        </button>
      </div>
    </header>
  );
}
