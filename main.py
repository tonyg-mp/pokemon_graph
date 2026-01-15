import os
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from neo4j import GraphDatabase
from pydantic import BaseModel, Field


NEO4J_URI = os.getenv("NEO4J_URI", "neo4j://127.0.0.1:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "asdfasdf")
AUTH = (NEO4J_USER, NEO4J_PASSWORD)


def _norm_name(s: str) -> str:
    return s.strip()


def _norm_type(s: str) -> str:
    s = s.strip()
    return s[:1].upper() + s[1:].lower() if s else s


class PokemonGraph:
    def __init__(self, uri: str, auth: tuple[str, str]):
        self.driver = GraphDatabase.driver(uri, auth=auth)

    def close(self) -> None:
        self.driver.close()

    def clear_all(self) -> None:
        def _tx(tx):
            tx.run("MATCH (n) DETACH DELETE n")

        with self.driver.session() as session:
            session.execute_write(_tx)

    def seed_demo_graph(self) -> None:
        cypher = """
        MERGE (fire:Type {name: 'Fire'})
        MERGE (water:Type {name: 'Water'})
        MERGE (grass:Type {name: 'Grass'})

        MERGE (water)-[:STRONG_AGAINST]->(fire)
        MERGE (fire)-[:STRONG_AGAINST]->(grass)

        MERGE (c1:Pokemon {name: 'Charmander'})
        MERGE (c2:Pokemon {name: 'Charmeleon'})
        MERGE (c3:Pokemon {name: 'Charizard'})
        MERGE (c1)-[:EVOLVES_TO]->(c2)-[:EVOLVES_TO]->(c3)
        MERGE (c1)-[:IS_TYPE]->(fire)

        MERGE (s1:Pokemon {name: 'Squirtle'})
        MERGE (s2:Pokemon {name: 'Wartortle'})
        MERGE (s3:Pokemon {name: 'Blastoise'})
        MERGE (s1)-[:EVOLVES_TO]->(s2)-[:EVOLVES_TO]->(s3)
        MERGE (s1)-[:IS_TYPE]->(water)
        """

        def _tx(tx):
            tx.run(cypher)

        with self.driver.session() as session:
            session.execute_write(_tx)

    def get_strategic_evolutions(self, target_type: str) -> list[dict[str, Any]]:
        with self.driver.session() as session:
            query = """
            MATCH (start:Pokemon)-[:EVOLVES_TO*2]->(final:Pokemon)
            MATCH (start)-[:IS_TYPE]->(my_type:Type)-[:STRONG_AGAINST]->(enemy:Type {name: $target_type})
            RETURN start.name AS base, final.name AS evolution, my_type.name AS type
            """
            result = session.run(query, target_type=_norm_type(target_type))
            return [record.data() for record in result]

    def add_pokemon(
        self,
        name: str,
        types: list[str],
        predecessor: Optional[str] = None,
        successor: Optional[str] = None,
    ) -> dict[str, Any]:
        name = _norm_name(name)
        types = [_norm_type(t) for t in types]
        predecessor = _norm_name(predecessor) if predecessor else None
        successor = _norm_name(successor) if successor else None

        def _tx(tx):
            tx.run("MERGE (:Pokemon {name: $name})", name=name)

            if types:
                tx.run(
                    """
                    MATCH (p:Pokemon {name: $name})
                    UNWIND $types AS tname
                    MERGE (t:Type {name: tname})
                    MERGE (p)-[:IS_TYPE]->(t)
                    """,
                    name=name,
                    types=types,
                )

            if predecessor:
                tx.run(
                    """
                    MERGE (prev:Pokemon {name: $prev})
                    MERGE (p:Pokemon {name: $name})
                    MERGE (prev)-[:EVOLVES_TO]->(p)
                    """,
                    prev=predecessor,
                    name=name,
                )

            if successor:
                tx.run(
                    """
                    MERGE (p:Pokemon {name: $name})
                    MERGE (nxt:Pokemon {name: $nxt})
                    MERGE (p)-[:EVOLVES_TO]->(nxt)
                    """,
                    name=name,
                    nxt=successor,
                )

            return {
                "name": name,
                "types_added": types,
                "predecessor": predecessor,
                "successor": successor,
            }

        with self.driver.session() as session:
            return session.execute_write(_tx)

    def update_pokemon(
        self,
        name: str,
        new_name: Optional[str] = None,
        set_types: Optional[list[str]] = None,
        set_predecessor: Optional[str] = None,
        clear_predecessor: bool = False,
        set_successor: Optional[str] = None,
        clear_successor: bool = False,
    ) -> dict[str, Any]:
        name = _norm_name(name)
        new_name = _norm_name(new_name) if new_name else None
        set_types = ([_norm_type(t) for t in set_types] if set_types is not None else None)
        set_predecessor = _norm_name(set_predecessor) if set_predecessor else None
        set_successor = _norm_name(set_successor) if set_successor else None

        def _tx(tx):
            rec = tx.run("MATCH (p:Pokemon {name:$name}) RETURN p.name AS name", name=name).single()
            if not rec:
                raise ValueError(f"Pokemon not found: {name}")

            current = name
            if new_name and new_name != name:
                rec2 = tx.run(
                    """
                    MATCH (p:Pokemon {name:$old})
                    SET p.name = $new
                    RETURN p.name AS name
                    """,
                    old=name,
                    new=new_name,
                ).single()
                current = rec2["name"]

            if set_types is not None:
                tx.run(
                    """
                    MATCH (p:Pokemon {name:$name})-[r:IS_TYPE]->(:Type)
                    DELETE r
                    """,
                    name=current,
                )
                if set_types:
                    tx.run(
                        """
                        MATCH (p:Pokemon {name:$name})
                        UNWIND $types AS tname
                        MERGE (t:Type {name:tname})
                        MERGE (p)-[:IS_TYPE]->(t)
                        """,
                        name=current,
                        types=set_types,
                    )

            if clear_predecessor:
                tx.run(
                    """
                    MATCH (:Pokemon)-[r:EVOLVES_TO]->(p:Pokemon {name:$name})
                    DELETE r
                    """,
                    name=current,
                )
            elif set_predecessor:
                tx.run(
                    """
                    MATCH (:Pokemon)-[r:EVOLVES_TO]->(p:Pokemon {name:$name})
                    DELETE r
                    """,
                    name=current,
                )
                tx.run(
                    """
                    MERGE (prev:Pokemon {name:$prev})
                    MERGE (p:Pokemon {name:$name})
                    MERGE (prev)-[:EVOLVES_TO]->(p)
                    """,
                    prev=set_predecessor,
                    name=current,
                )

            if clear_successor:
                tx.run(
                    """
                    MATCH (p:Pokemon {name:$name})-[r:EVOLVES_TO]->(:Pokemon)
                    DELETE r
                    """,
                    name=current,
                )
            elif set_successor:
                tx.run(
                    """
                    MATCH (p:Pokemon {name:$name})-[r:EVOLVES_TO]->(:Pokemon)
                    DELETE r
                    """,
                    name=current,
                )
                tx.run(
                    """
                    MERGE (p:Pokemon {name:$name})
                    MERGE (nxt:Pokemon {name:$nxt})
                    MERGE (p)-[:EVOLVES_TO]->(nxt)
                    """,
                    name=current,
                    nxt=set_successor,
                )

            return {
                "name": current,
                "types_set": set_types,
                "predecessor_set": set_predecessor,
                "predecessor_cleared": clear_predecessor,
                "successor_set": set_successor,
                "successor_cleared": clear_successor,
            }

        with self.driver.session() as session:
            return session.execute_write(_tx)

    def create_type(self, name: str) -> dict[str, Any]:
        name = _norm_type(name)

        def _tx(tx):
            tx.run("MERGE (:Type {name:$name})", name=name)
            return {"type": name}

        with self.driver.session() as session:
            return session.execute_write(_tx)

    def update_type(self, old_name: str, new_name: str) -> dict[str, Any]:
        old_name = _norm_type(old_name)
        new_name = _norm_type(new_name)

        def _tx(tx):
            rec = tx.run("MATCH (t:Type {name:$old}) RETURN t.name AS name", old=old_name).single()
            if not rec:
                raise ValueError(f"Type not found: {old_name}")

            tx.run("MERGE (:Type {name:$new})", new=new_name)

            tx.run(
                """
                MATCH (a)-[r]->(t_old:Type {name:$old})
                MATCH (t_new:Type {name:$new})
                MERGE (a)-[r2:IS_TYPE]->(t_new)
                WITH r, r2
                DELETE r
                """,
                old=old_name,
                new=new_name,
            )

            tx.run(
                """
                MATCH (t_old:Type {name:$old})-[r:STRONG_AGAINST]->(b:Type)
                MATCH (t_new:Type {name:$new})
                MERGE (t_new)-[:STRONG_AGAINST]->(b)
                DELETE r
                """,
                old=old_name,
                new=new_name,
            )

            tx.run(
                """
                MATCH (a:Type)-[r:STRONG_AGAINST]->(t_old:Type {name:$old})
                MATCH (t_new:Type {name:$new})
                MERGE (a)-[:STRONG_AGAINST]->(t_new)
                DELETE r
                """,
                old=old_name,
                new=new_name,
            )

            tx.run("MATCH (t:Type {name:$old}) DETACH DELETE t", old=old_name)

            return {"type": new_name, "renamed_from": old_name}

        with self.driver.session() as session:
            return session.execute_write(_tx)

    def delete_type(self, name: str) -> dict[str, Any]:
        name = _norm_type(name)

        def _tx(tx):
            rec = tx.run("MATCH (t:Type {name:$name}) RETURN t.name AS name", name=name).single()
            if not rec:
                raise ValueError(f"Type not found: {name}")
            tx.run("MATCH (t:Type {name:$name}) DETACH DELETE t", name=name)
            return {"deleted_type": name}

        with self.driver.session() as session:
            return session.execute_write(_tx)


db: Optional[PokemonGraph] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db
    db = PokemonGraph(NEO4J_URI, AUTH)
    yield
    db.close()


app = FastAPI(lifespan=lifespan)


class PokemonCreate(BaseModel):
    name: str
    types: list[str] = Field(default_factory=list)
    predecessor: Optional[str] = None
    successor: Optional[str] = None


class PokemonUpdate(BaseModel):
    new_name: Optional[str] = None
    set_types: Optional[list[str]] = None
    set_predecessor: Optional[str] = None
    clear_predecessor: bool = False
    set_successor: Optional[str] = None
    clear_successor: bool = False


class TypeCreate(BaseModel):
    name: str

class TypeUpdate(BaseModel):
    new_name: str

@app.get("/")
def read_root():
    return {"message": "Pokemon Graph API is live!"}


@app.get("/counters/{type}")
def find_counters(type: str):
    """
    Returns all the Pokemon that counter this type
    """
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    return {"suggestions": db.get_strategic_evolutions(type)}


@app.post("/admin/clear")
def clear_database():
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    db.clear_all()
    return {"ok": True, "message": "Cleared all nodes and relationships."}


@app.post("/admin/seed")
def seed_database():
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    db.seed_demo_graph()
    return {"ok": True, "message": "Seeded the demo graph."}


@app.post("/pokemon")
def add_pokemon(body: PokemonCreate):
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    return db.add_pokemon(
        name=body.name,
        types=body.types,
        predecessor=body.predecessor,
        successor=body.successor,
    )


@app.patch("/pokemon/{name}")
def update_pokemon(name: str, body: PokemonUpdate):
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    try:
        return db.update_pokemon(
            name=name,
            new_name=body.new_name,
            set_types=body.set_types,
            set_predecessor=body.set_predecessor,
            clear_predecessor=body.clear_predecessor,
            set_successor=body.set_successor,
            clear_successor=body.clear_successor,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/types")
def create_type(body: TypeCreate):
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    return db.create_type(body.name)


@app.patch("/types/{name}")
def rename_type(name: str, body: TypeUpdate):
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    try:
        return db.update_type(name, body.new_name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.delete("/types/{name}")
def delete_type(name: str):
    if db is None:
        raise HTTPException(status_code=500, detail="Database not initialized")
    try:
        return db.delete_type(name)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
