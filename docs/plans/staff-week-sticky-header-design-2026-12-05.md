# 職員の週リスト：日付の見出しだけを上に残す（設計 2026-12-05）

PO 決定 2026-12-05。対象はスケジュールの［職員］×［週］×［リスト］（`StaffWeekBoard`）。同じ部品を使う［職員］×［1 日］×［リスト］も同じ動きになる。

## 目的
- 下へスクロールしても、日付・曜日の見出し行（「職員氏名」「12/7（月）」…）だけが上に残る。
- 同期の帯（SyncBar）・イベントの帯・「取消を表示」などは今までどおり流れて消える。
- 横スクロールでは見出しが表と一緒に動き、氏名の列は今までどおり左に残る。
- 列の幅は今と同じに見える。

## 原因
見出しの `th` は `components/ui/synced-h-scroll.tsx` の本体 `div`（`overflow-x-auto`）の中にある。
この `div` がスクロールの箱になるため、`sticky top-0` は外側の縦スクロール（lg 以上は左ペイン、lg 未満は AppShell の `main`）に効かない。

## 変える場所（画面だけ・API/DB は変えない）
- `components/ui/synced-h-scroll.tsx`
  - `stickyHeader?: React.ReactNode` を足す。渡されたときは、上の横バーと見出しを 1 つの sticky の箱（`z-[3]`）にまとめる。並びは「横バー → 見出し」。
  - 見出しは `overflow-hidden` の箱に入れ、本体の `scrollLeft` を本体の scroll のたびに写す（上の横バーと同じしくみ）。見出しの上の横ホイールは本体へ渡す。
  - 渡さないときの見た目・動きは今と同じ（ほかの呼び出し元は変わらない）。
- `components/schedule/v2/StaffWeekBoard.tsx`
  - 見出しを本体の `<table>` から外し、別の `<table>`（`table-fixed`）として `stickyHeader` に渡す。
  - 今の見出しが列の幅に効いていたのは `min-w-[9rem]`／`min-w-[11rem]` だけ（文字は最小幅より短い）。これを本体の 1 行目以降のセル（氏名の列・各曜日の列）へ移し、本体の列幅を今と同じに保つ。
  - 本体の 1 行目のセルの境目を `getBoundingClientRect` で測り（`ResizeObserver` と描画のたび）、見出しの `<colgroup>` と表の幅に当てる。測れない（幅 0）ときは当てない。
  - 1 日だけのとき（`isDay`）は本体の `colgroup`（氏名 200px・残りはその日）を今のまま残し、見出しも測った幅で合わせる。
- `CourseDayTablePanel.tsx` は触らない（別の作業が帯を触っているため）。

## 試験の観点（vitest）
- `SyncedHScroll`：`stickyHeader` が上の sticky の箱に入る／本体の scroll で見出しの `scrollLeft` がそろう／上の横バーを動かしても見出しがそろう／渡さないときは今のまま。
- `StaffWeekBoard`：見出しが sticky の箱に出る（本体の表に `thead` がない）／測った幅が見出しの `col` と表の幅に当たる／1 日だけのときも見出しと件数（`staff-week-day-summary-*`）が出る。
- 既存の `StaffWeekBoard`・`CourseDayTablePanel-cockpit`・`synced-h-scroll` の試験が通る。

## 仕上げ（同日・PO「小さな見た目のずれも残さない」）
- 縦線のずれ：見出しと本体の表をどちらも `border-separate border-spacing-0` にし、線はセルの右と下にだけ引く（行の `border-b` はセルへ移した）。測った幅は小数のまま `col` と表の幅に当てる。
- 見出しの下へのドロップ：`SyncedHScroll` の sticky の箱に `data-dnd-cover` を付け、盤面の `DndContext` の当たり判定を `coverAwareCollisionDetection`（`courseDnd.ts`）にした。見出しの本体に属する droppable は、見えている部分（見出しの下端より下・見出しの左右の幅の内）に切り詰め、ポインタが見出しの上にあるときは落とし先にしない。ほかの droppable（プールなど）と、見出しが無い画面は今までどおり `rectIntersection`。ブラウザ標準の DnD（コース帯・訪問帯）は、見出しの要素が受けるので落ちない。
- 印刷：アプリの枠（`AppShell`）が画面の高さで切れるため、印刷は画面に見えているぶんだけになる。見出しは sticky の箱 1 か所にしかないので 2 重には出ない（変更なし）。
- lg 未満：`main` がスクロールし、見出しは `main` の上端に張り付く。`main` の中に固定の要素はない（ヘッダーは `main` の外）。コンパクト表示は上部の道具を畳むだけで、盤面の形は変わらない（変更なし）。

## リスク・確かめていないこと
- 実際の画面（75% 表示・Mac・スマホ幅）での線の重なりと、ドラッグで見出しの上に離したときの動きは実機で確かめる。
- ドラッグ中の自動スクロールは、ペインの端で効くしくみのままなので変わらない見込み。
