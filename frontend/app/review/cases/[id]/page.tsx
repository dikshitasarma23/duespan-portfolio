import Workspace from "../../../workspace";

export default async function CasePage({ params }: { params: Promise<{ id: string }> }) {
  return <Workspace screen="review" caseId={(await params).id} />;
}
