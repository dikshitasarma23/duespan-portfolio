import Workspace from "../../../workspace";

export default async function ApplicationPage({ params }: { params: Promise<{ id: string }> }) {
  return <Workspace screen="portal" caseId={(await params).id} />;
}
