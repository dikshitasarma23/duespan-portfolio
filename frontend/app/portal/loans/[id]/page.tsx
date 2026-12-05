import Workspace from "../../../workspace";

export default async function LoanPage({ params }: { params: Promise<{ id: string }> }) {
  return <Workspace screen="portal" loanId={(await params).id} />;
}
