import "./globals.css";

export const metadata = {
  title: "Price alerts",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
