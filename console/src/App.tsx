import { useState } from "react";
import AppLayout from "@cloudscape-design/components/app-layout";
import SideNavigation from "@cloudscape-design/components/side-navigation";
import TopNavigation from "@cloudscape-design/components/top-navigation";

import TracePage from "./pages/TracePage";
import PlaygroundPage from "./pages/PlaygroundPage";
import StressTestPage from "./pages/StressTestPage";
import SavingsDashboardPage from "./pages/SavingsDashboardPage";
import SettingsPage from "./pages/SettingsPage";

// ---------------------------------------------------------------------------
// Vỏ (shell) ứng dụng Console: AppLayout của Cloudscape với điều hướng tới
// năm trang (Trace, Playground, Stress Test, Savings, Settings).
//
// Định tuyến (task 16.1): mỗi mục điều hướng render đúng component trang tương
// ứng ở vùng nội dung. Logic từng trang được hiện thực ở các task 16.x.
// ---------------------------------------------------------------------------

type PageId = "trace" | "playground" | "stress" | "savings" | "settings";

interface PageDef {
  id: PageId;
  href: string;
  title: string;
  render: () => JSX.Element;
}

const PAGES: PageDef[] = [
  { id: "trace", href: "#/trace", title: "Trace", render: () => <TracePage /> },
  {
    id: "playground",
    href: "#/playground",
    title: "Playground",
    render: () => <PlaygroundPage />,
  },
  {
    id: "stress",
    href: "#/stress",
    title: "Stress Test",
    render: () => <StressTestPage />,
  },
  {
    id: "savings",
    href: "#/savings",
    title: "Savings",
    render: () => <SavingsDashboardPage />,
  },
  {
    id: "settings",
    href: "#/settings",
    title: "Settings",
    render: () => <SettingsPage />,
  },
];

export default function App() {
  const [activePage, setActivePage] = useState<PageId>("trace");

  const active = PAGES.find((p) => p.id === activePage) ?? PAGES[0];

  return (
    <>
      <TopNavigation identity={{ href: "#/", title: "Cloak Gate Console" }} />
      <AppLayout
        contentType="default"
        navigation={
          <SideNavigation
            activeHref={active.href}
            header={{ href: "#/", text: "Cloak Gate Console" }}
            items={PAGES.map((p) => ({
              type: "link",
              text: p.title,
              href: p.href,
            }))}
            onFollow={(event) => {
              event.preventDefault();
              const target = PAGES.find((p) => p.href === event.detail.href);
              if (target) {
                setActivePage(target.id);
              }
            }}
          />
        }
        toolsHide
        content={active.render()}
      />
    </>
  );
}
