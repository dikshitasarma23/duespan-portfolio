import Workspace from "../../../workspace";

export default async function TransferPage({ params }: { params: Promise<{ id: string }> }) {
  return <Workspace screen="operations" transferId={(await params).id} />;
}
