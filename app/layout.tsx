import "./globals.css";
import type { Metadata } from "next";
import { SearchBox } from "@/components/Search";

export const metadata: Metadata = {
  title: "ARTREND — 미술 전문가를 위한 리서치",
  description: "미술 전문가가 전시·작가·시장 정보를 근거와 함께 탐색하는 리서치 서비스. 확인된 활동, 공개 거래 사례와 출처를 함께 읽습니다.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ko">
      <body>
        {children}
        <SearchBox />
      </body>
    </html>
  );
}
