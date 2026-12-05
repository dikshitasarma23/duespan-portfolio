import Workspace from "../../../workspace";

export default async function JournalPage({ params }: { params: Promise<{ id: string }> }) {
  return <Workspace screen="audit" auditJournals journalId={(await params).id} />;
}
