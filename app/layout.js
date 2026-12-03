import "./globals.css";

export const metadata = {
  title: "MSE Engenharia - Validador de Gestão Documental",
  description: "Central MSE para validação de documentos de gestão documental.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="pt-BR">
      <body>{children}</body>
    </html>
  );
}
