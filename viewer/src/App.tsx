import { typeOf } from "./api/explorer";
import { AsOfBar } from "./components/AsOfBar";
import { Inspector } from "./components/Inspector";
import { ObjectTable } from "./components/ObjectTable";
import { TypeList } from "./components/TypeList";
import { asOf, useRoute } from "./route";

export function App() {
  const [route, navigate] = useRoute();
  // Going to an object shows its type's table, with the object beside it
  const open = (objectId: string) => navigate({ type: typeOf(objectId), object: objectId, panel: null });
  return (
    <div className="app">
      <header className="top">
        <h1>pypersistable viewer</h1>
        <AsOfBar route={route} onChange={navigate} />
      </header>
      <TypeList chosen={route.type} onChoose={(type) => navigate({ type, object: null, panel: null })} />
      <main>
        {route.type ? (
          <ObjectTable
            key={route.type}
            typeName={route.type}
            asOf={asOf(route)}
            selected={route.object}
            onInspect={(object, panel) => navigate(panel === undefined ? { object } : { object, panel })}
            onOpen={open}
          />
        ) : (
          <div className="note">Choose a type to see its objects.</div>
        )}
      </main>
      {route.object && (
        <Inspector
          key={route.object}
          objectId={route.object}
          panel={route.panel}
          asOf={asOf(route)}
          onPanel={(panel) => navigate({ panel })}
          onOpen={open}
          onClose={() => navigate({ object: null, panel: null })}
        />
      )}
    </div>
  );
}
