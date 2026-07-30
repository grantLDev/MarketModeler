import type { Metadata } from 'next';
import './theme.css';
import './layout.css';

export const metadata: Metadata = {
  title: 'MARKET MODELER — prediction market model builder',
  description:
    'Build, backtest and stress-test prediction market strategies on real Kalshi and Polymarket history.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
